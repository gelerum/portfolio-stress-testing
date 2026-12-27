# Portfolio

[Portfolio RPC](portfolio_rpc.py) serves the bytes and SHA-256 digest of one published snapshot at `portfolio:50058` in Compose. The Gateway supplies the bytes to Discovery; Scenario Agent independently checks the revision against the request and applicable manifest. Reads do not refresh holdings or contact the broker.

## Serve a snapshot

Set `PORTFOLIO_RPC_TOKEN` in the root `.env`. Use `PORTFOLIO_HOST_DIR` for the read-only directory mount and `PORTFOLIO_FILE` for the filename. Mounting the directory rather than a single file permits atomic replacement. See the [educational example](../scenario-discovery/examples/portfolio.json).

For `503 portfolio_not_available`, check container access:

```bash
docker compose -f compose.yaml --profile recommendations exec -T portfolio sh -c 'test -r "$PORTFOLIO_PATH"'
```

Check directory traversal as well as file readability. Rootless UID mappings can differ from host ownership. Set `PORTFOLIO_READER_UID` and `PORTFOLIO_READER_GID` appropriately rather than making private holdings world-readable.

## Optional read-only import

The [T-Invest importer](tinvest_snapshot.py) is a separate operator action, not a UI synchronization feature. Use an authorized read-only `T_INVEST_TOKEN` and `T_INVEST_PORTFOLIO_ACCOUNT_ID` in the root `.env`. From the repository root, replace the destination with a private path outside Git:

```bash
uv run --project services/portfolio --locked python services/portfolio/tinvest_snapshot.py /path/to/holdings/portfolio.json
```

The importer calls `OperationsService/GetPortfolio` and resolves instrument UIDs through `ShareBy` or `EtfBy`. It accepts long shares and ETFs priced in RUB. Cash is excluded; unsupported types, short positions and missing prices are rejected. The importer publishes a private file by atomic replacement, leaving the previous snapshot in place on import failure. The RPC container does not require the broker token or account ID.

Review the new snapshot and update matching scenario pins. The capture has a new ID; an old approval does not bind it automatically. Broker `as_of` is the response capture time, not a historical exchange date. Market Data supplies the time series separately.
