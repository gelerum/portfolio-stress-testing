"""Register or independently review exact issuer-credit release candidates; never approves."""

import argparse
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import grpc

MODULES = ('fixed_bond_two_flows', 'bond_default_recovery', 'pilot_issuer_positions')
ROOT = Path(__file__).resolve().parents[1]


def auth(role):
    return (('authorization', 'Bearer ' + os.environ[role]),)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=('register', 'review'))
    parser.add_argument('--module', choices=MODULES, help='Qualify only one of the pinned candidates')
    args = parser.parse_args()
    pb, rpc = grpc.protos_and_services('module_registry/v1/registry.proto')
    results = []
    with grpc.insecure_channel(os.environ.get('REGISTRY_TARGET', 'module-registry:50051')) as channel:
        registry = rpc.ModuleRegistryStub(channel)
        candidates = []
        for name in (args.module,) if args.module else MODULES:
            raw = (ROOT / 'services/module-registry/modules/base' / f'{name}.v1.yaml').read_bytes()
            ref = pb.ModuleRef(id=name, version=1, sha256=hashlib.sha256(raw).digest())
            candidates.append((ref, raw))
        if args.stage == 'register':
            for ref, raw in candidates:
                origin = uuid5(NAMESPACE_URL, f't-simulation/issuer-credit/{ref.id}/{ref.sha256.hex()}')
                version = registry.Register(pb.RegisterRequest(yaml=raw, origin_run_id=str(origin)),
                                            metadata=auth('REGISTRY_BUILDER_TOKEN'), timeout=10)
                if version.ref != ref:
                    raise RuntimeError('Registry returned a different reference')
                results.append({'module': ref.id, 'version': ref.version, 'sha256': ref.sha256.hex()})
        else:
            from server import Reviewer

            review_pb, review_rpc = grpc.protos_and_services('review_agent/v1/review.proto')
            reviewer = Reviewer(registry, os.environ['REVIEW_WORKFLOW_TOKEN'], os.environ['REGISTRY_REVIEWER_TOKEN'],
                                os.environ.get('LLM_BASE_URL', 'http://llm-gateway:8080/v1'), os.environ['REVIEW_MODEL'])
            server = grpc.server(ThreadPoolExecutor(max_workers=1))
            review_rpc.add_ReviewAgentServicer_to_server(reviewer, server)
            port = server.add_insecure_port('127.0.0.1:0')
            server.start()
            try:
                with grpc.insecure_channel(f'127.0.0.1:{port}') as review_channel:
                    stub = review_rpc.ReviewAgentStub(review_channel)
                    for ref, _ in candidates:
                        receipt = stub.Review(review_pb.ReviewRequest(ref=ref),
                                              metadata=auth('REVIEW_WORKFLOW_TOKEN'), timeout=150)
                        results.append({'module': ref.id, 'version': ref.version, 'sha256': ref.sha256.hex(),
                                        'review_id': receipt.review_id, 'passed': receipt.outcome == pb.PASSED})
            finally:
                server.stop(0).wait()
    print(json.dumps(results, indent=2))
    return 0 if all(row.get('passed', True) for row in results) else 1


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except grpc.RpcError as error:
        raise SystemExit(f'qualification RPC: {error.code().name}: {error.details()}') from None
