# Portfolio stress-test client

The React and TypeScript client presents a mobile-style portfolio, scenario selection and reports. The surrounding brokerage screens are illustrative. There is no order routing or social integration. User-facing labels are in Russian.

## Recommendations and reports

Follow the [root setup](../../README.md#configure-a-local-service-stack) and open <http://127.0.0.1:8081> (`RECOMMENDATIONS_FRONTEND_PORT`). The frontend proxies `/api` to `recommendations-gateway`. The configured [Portfolio snapshot](../portfolio/README.md), not the illustrated account balance, supplies the stress-test holdings.

[The client](src/main.tsx) reads `GET /api/v1/scenarios`. Only an explicit refresh starts a new search. The previous cards remain available until a nonempty replacement arrives. An error or empty search does not clear them. The server retains the current selection across page reloads. See the [Gateway API](../api-gateway/README.md) for request fields and recovery.

The stress-test view can submit a supported card or custom text, follow asynchronous jobs and reopen saved reports. Compare the selected date and coverage before comparing numbers. [Decision charts](src/decision.tsx) separate the effect of trading from the effect of the shock. [Saved reports](src/saved-reports.tsx) contain provenance and export logic. Treat the browser profile and exported financial data as private.

## Local development

Use Node.js 22.12+ or a compatible later release and npm. With a configured Gateway already listening on the host:

```bash
cd services/frontend
npm ci
npm run build
API_GATEWAY_URL=http://127.0.0.1:8001 npm run dev
```

The build checks TypeScript and creates `dist/`. For a built preview use `API_GATEWAY_URL=http://127.0.0.1:8001 npm run preview` (normally port 4173). The [Vite proxy](vite.config.js) defaults to port 8000 if no override is given. A successful build does not verify the live API.

## Legacy demo

From the repository root on Linux, set `SIM_SNAPSHOT_HOST_DIR` to a readable directory containing the matching `manifest.json` and CSV files. The historical default is `legacy/research_v2/core/snapshots/2026-11-20`; the CSV files are not included in Git. `/snapshot` is a container path.

```bash
DEMO_UID="$(id -u)" DEMO_GID="$(id -g)" docker compose -f compose.yaml --env-file /dev/null --profile legacy-demo up --build
```

Open <http://localhost:8080> (`FRONTEND_PORT`) and navigate from Portfolio to Analytics, Portfolio Risk and Stress Test. This path uses a fixed catalog and synchronous `tsim2.engine.simulate` calls. There is no durable queue, saved history or custom-text execution. Missing or invalid snapshot files prevent calculation. Without Docker, start `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=legacy/research_v2/core python3 services/api-gateway/gateway.py` from the root and use Vite's default proxy.

For rootless Podman use `PODMAN_USERNS=keep-id` with the same UID/GID and snapshot settings, and `podman-compose` in place of `docker compose`. `SIM_SNAPSHOT_MOUNT_MODE=ro,Z` requests SELinux relabeling; use it only on a dedicated snapshot directory.

## Asset and data provenance

The light mobile layout references supplied screenshots. Circular instrument icons in `public/instruments/` were cropped from `Screenshot_20261202_093227.jpg`; SNGS uses a letter instead. The [public demo preparation script](../../examples/prepare_public_demo.py) uses archived marks for educational holdings. Repricing fixed positions does not reconstruct historical trades, distributions or the account shown in the screenshots.
