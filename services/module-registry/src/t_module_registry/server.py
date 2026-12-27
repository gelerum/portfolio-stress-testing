"""Internal gRPC adapter. Caller capabilities are separate from review evidence."""

import hmac
import logging
import os
import signal
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import grpc
import psycopg
from psycopg_pool import ConnectionPool, PoolTimeout

from .store import Ref, RegistryError, Store

pb, rpc = grpc.protos_and_services("module_registry/v1/registry.proto")
_ROLES = ("builder", "reviewer", "developer", "coordinator")
LOG = logging.getLogger(__name__)


def _uuid(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:
        raise RegistryError("INVALID_ARGUMENT", "expected UUID") from None


def _ref(value) -> Ref:
    return Ref(value.id, value.version, value.sha256)


def _response(version):
    return pb.ModuleVersion(
        ref=pb.ModuleRef(id=version.ref.id, version=version.ref.version, sha256=version.ref.sha256),
        yaml=version.yaml,
        status=pb.Status.Value(version.status),
    )


class RegistryService(rpc.ModuleRegistryServicer):
    def __init__(self, store: Store, tokens: dict[str, str]):
        if set(tokens) != set(_ROLES) or len(set(tokens.values())) != len(_ROLES) or any(
            len(value) < 32 or not value.isascii() or not value.isalnum() for value in tokens.values()
        ):
            raise ValueError("configure four distinct ASCII alphanumeric tokens of at least 32 characters")
        self.store = store
        self.tokens = {role: f"Bearer {token}".encode("ascii") for role, token in tokens.items()}

    def _call(self, context, role, operation):
        auth = [value for key, value in context.invocation_metadata() if key == "authorization"]
        if (
            len(auth) != 1
            or not auth[0].isascii()
            or not hmac.compare_digest(auth[0].encode("ascii"), self.tokens[role])
        ):
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "caller does not have the required capability")
        try:
            return operation()
        except RegistryError as exc:
            context.abort(grpc.StatusCode[exc.code], str(exc))
        except (psycopg.Error, PoolTimeout) as exc:
            LOG.error("Module Registry database operation failed (%s)", type(exc).__name__)
            context.abort(grpc.StatusCode.UNAVAILABLE, "registry storage unavailable")

    def Register(self, request, context):
        return self._call(
            context, "builder", lambda: _response(self.store.register(request.yaml, _uuid(request.origin_run_id)))
        )

    def GetForReview(self, request, context):
        return self._call(context, "reviewer", lambda: _response(self.store.get_for_review(_ref(request.ref))))

    def RecordReview(self, request, context):
        def record():
            if request.outcome not in (pb.PASSED, pb.FAILED):
                raise RegistryError("INVALID_ARGUMENT", "explicit review outcome required")
            review_id = self.store.record_review(
                _ref(request.ref), request.outcome == pb.PASSED, request.evidence_json, "reviewer"
            )
            return pb.ReviewReceipt(review_id=str(review_id))

        return self._call(context, "reviewer", record)

    def Approve(self, request, context):
        return self._call(
            context,
            "developer",
            lambda: _response(self.store.approve(_ref(request.ref), _uuid(request.review_id), "developer")),
        )

    def FindApproved(self, request, context):
        def search():
            return pb.FindApprovedResult(refs=[pb.ModuleRef(id=ref.id, version=ref.version, sha256=ref.sha256)
                                               for ref in self.store.find_approved(request.module_id, request.before_version)])

        return self._call(context, "coordinator", search)

    def Resolve(self, request, context):
        return self._call(
            context,
            "coordinator",
            lambda: _response(self.store.resolve(_ref(request.ref), _uuid(request.run_id))),
        )


def create_server(store: Store, tokens: dict[str, str]) -> grpc.Server:
    service = RegistryService(store, tokens)
    server = grpc.server(
        ThreadPoolExecutor(max_workers=8),
        maximum_concurrent_rpcs=16,
        options=(("grpc.max_receive_message_length", 300_000), ("grpc.max_send_message_length", 300_000)),
    )
    rpc.add_ModuleRegistryServicer_to_server(service, server)
    return server


def main():
    logging.basicConfig(level=logging.INFO)
    kwargs = {
        "host": os.environ.get("REGISTRY_DB_HOST", "module-registry-db"),
        "dbname": os.environ["POSTGRES_DB"],
        "user": os.environ["POSTGRES_USER"],
        "password": os.environ["POSTGRES_PASSWORD"],
        "connect_timeout": 5,
    }
    tokens = {role: os.environ[f"REGISTRY_{role.upper()}_TOKEN"] for role in _ROLES}
    with ConnectionPool(kwargs=kwargs, min_size=1, max_size=8, timeout=5, open=False) as pool:
        pool.wait(timeout=30)
        store = Store(pool)
        store.initialize()
        server = create_server(store, tokens)
        server.add_insecure_port("0.0.0.0:50051")
        signal.signal(signal.SIGTERM, lambda *_: server.stop(grace=5))
        server.start()
        try:
            server.wait_for_termination()
        finally:
            server.stop(grace=5).wait()


if __name__ == "__main__":
    main()
