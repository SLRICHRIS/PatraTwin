# Read-only telemetry feed

The team computer collects [real device observations](collector.md) into SQLite.
The public Streamlit server reads a recent window over authenticated HTTPS.
The feed has one read-only endpoint. It exports measurement records and status
flags. It never exports the raw audit log, image files, secrets or commands.

## Prepare the project computer

1. Verify that the collector or [recording importer](telemetry.md) has created
   the database. Synchronise the host and device clocks to UTC. Keep the
   ledger on local storage with restricted file permissions.
2. Set `PATRA_DB` to the existing SQLite file in the exporter process
   environment. Use a service account with read access only. A live database
   using write-ahead logging also needs access to the SQLite sidecar files.
3. Generate a random token in a trusted local session. Python's
   `secrets.token_urlsafe(32)` produces a suitable value. Supply the same token
   to the exporter through `PATRA_FEED_TOKEN` and to Streamlit through secrets.
   Keep it out of Git, shell history, URLs and logs. The exporter requires at
   least 32 bearer-token characters.
4. For a local connectivity check run the command below. It binds only to
   `127.0.0.1:8765` and requires the token even on loopback.

```sh
python -m patratwin.feed_server
```

In a second local terminal with access to the service environment, verify the
status and byte count without printing the token or payload.

```sh
python - <<'PY'
import os
from urllib.request import ProxyHandler, Request, build_opener

request = Request("http://127.0.0.1:8765/v1/events")
request.add_header("Authorization", "Bearer " + os.environ["PATRA_FEED_TOKEN"])
with build_opener(ProxyHandler({})).open(request, timeout=5) as response:
    print(response.status, response.headers.get_content_type(), len(response.read()))
PY
```

## Connect the hosted app

- The included [Python HTTP server](https://docs.python.org/3.12/library/security_warnings.html)
  is for a trusted local check. For continuous use, run the WSGI factory
  `patratwin.feed_server:create_app()` on a maintained production WSGI server
  bound to loopback, supervised by the team's service manager.
- Place a team-managed TLS reverse proxy or authenticated outbound tunnel in
  front of that loopback service. Expose only `GET /v1/events` on a fixed HTTPS
  hostname. Forward the Authorization header, disable response caching, restrict
  request rates and timeouts, and redact request credentials. Block other routes.
  Do not forward raw port 8765 to the internet. The existing SQLite file,
  broker and controller remain on the protected network.
- Set `PATRA_FEED_URL` to the exact HTTPS endpoint, ending in `/v1/events`
  with no redirect, query, user info or fragment. The app needs a certificate
  trusted by the hosting environment. Add the matching `PATRA_FEED_TOKEN` in
  [Streamlit secrets](deployment.md). Do not set `PATRA_DB` on the hosted app.
- Review which observations and identifiers the public page can disclose
  before enabling the feed. Restrict GitHub write access. To rotate the
  token, replace it on the team computer, restart the exporter, then update
  Streamlit secrets. Requests fail closed until both sides match.

## Endpoint contract

The client sends `Authorization: Bearer <token>` in the HTTP header. The service
uses a [read-only SQLite URI](https://docs.python.org/3/library/sqlite3.html#how-to-work-with-sqlite-uris)
and one consistent snapshot. Responses include `Cache-Control: private, no-store`.
Keep the same policy at the gateway. See the
[OWASP REST guidance](https://cheatsheetseries.owasp.org/cheatsheets/REST_Security_Cheat_Sheet.html).

| HTTP status | Meaning |
| --- | --- |
| 200 | UTF-8 `application/x-ndjson`. Empty body if there are no eligible observations. |
| 401 | Missing or incorrect bearer token. |
| 404 / 405 | Unknown path or query, or a method other than GET. |
| 503 | Unavailable ledger, malformed stored event or output limit exceeded. Check locally. |

Only validated [probe and visit events](telemetry.md) captured within the
previous 90 minutes and received by the snapshot time are eligible. The
service keeps at most 100 per pot and orders the combined result by capture
time and event ID. The maximum response is 900 events or 1 MiB. Invalid-probe
and missed-visit flags stay visible so a failed observation cannot silently
reveal an older value as current. The feed retains device capture timestamps.
Use the original ledger for receipt times, research evidence and historical
analysis.
