# Run and deploy PatraTwin

Use Python 3.12. The public app displays only supplied observations. Without
a configured source it starts with no observations. Keep the local SQLite
ledger, device credentials and physical control on the project computer.

## Local run

From the repository root, run these commands in a POSIX shell.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m streamlit run streamlit_app.py --server.address=127.0.0.1
```

On Windows, create the environment with `py -3.12 -m venv .venv` and activate
it using `.\.venv\Scripts\Activate.ps1` in PowerShell. Then run the same
`python -m` commands. Open [localhost](http://127.0.0.1:8501) if that is the
port printed by Streamlit. Press Ctrl+C to stop the server.

### Select one input source

| Mode | Configuration | Expected behaviour |
| --- | --- | --- |
| Disconnected | Leave all three settings absent | Empty plant records until data arrives |
| Local device ledger | Export only `PATRA_DB` in the Streamlit process environment | Open an existing SQLite file in read-only mode |
| Team-hosted feed | Set both `PATRA_FEED_URL` and `PATRA_FEED_TOKEN` in Streamlit secrets | Fetch the recent observation window from the [export service](feed.md) |

Configure the [MQTT collector](collector.md) or [import a real device recording](telemetry.md)
before using the local ledger. Never commit the database or a recording.
Keep the collector and exporter environments separate from the Streamlit
process. A partial feed configuration or simultaneous feed and local settings
produce a configuration error.

## Verify a change

In an activated, clean environment, run the same checks as CI.

```sh
python -m pip install -r dev/requirements.txt
python -m pip check
python -m ruff check .
python -m ruff format --check .
python -m pytest -q
python dev/smoke.py
```

The smoke test starts a server on a temporary loopback port and checks
[`/_stcore/health`](https://docs.streamlit.io/deploy/concepts/production-scaling)
before shutting it down. It checks server readiness. Exercise the user workflow
separately when reviewing a release.

## Public Streamlit Community Cloud deployment

1. Push the project to the public [SLRICHRIS/PatraTwin repository](https://github.com/SLRICHRIS/PatraTwin)
   on `main`. Confirm that `streamlit_app.py`, `requirements.txt` and `patratwin/`
   are at the root. Inspect the **Verify PatraTwin** run in **Actions**.
2. Open [Streamlit Community Cloud](https://share.streamlit.io/).
   [Connect GitHub](https://docs.streamlit.io/deploy/streamlit-community-cloud/get-started/connect-your-github-account)
   with an account that has admin access to this repository.
3. Select **Create app** and choose deployment from GitHub. Set repository
   `SLRICHRIS/PatraTwin`, branch `main`, file `streamlit_app.py` and Python
   **3.12** under **Advanced settings**. Leave secrets empty for the initial
   disconnected deployment.
4. Choose **Deploy** and inspect the build logs. Verify public access in a
   signed-out browser. With no source connected, check that the nine pots
   have no fabricated readings, forecasts or measured outcomes.
5. When the team approves displaying the measurements publicly, open
   [Secrets settings](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/secrets-management)
   and enter `PATRA_FEED_URL` and `PATRA_FEED_TOKEN` as top-level TOML strings.
   Follow the [feed guide](feed.md) to check the live connection. Anyone
   visiting the public app can see the readings it displays. Authentication
   protects the upstream endpoint and does not restrict viewers of the app.

See Streamlit's [deployment form](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy),
[sharing settings](https://docs.streamlit.io/deploy/streamlit-community-cloud/share-your-app)
and [automatic updates](https://docs.streamlit.io/deploy/streamlit-community-cloud/manage-your-app).
The deployed branch can update before CI finishes. Review changes, especially
code reading server secrets, and require the `verify` check before merging.
To roll back, revert the problematic commit through a pull request and rerun
the checks.

## Data and operating limits

Community Cloud [does not guarantee local storage persistence](https://docs.streamlit.io/develop/concepts/connections/connecting-to-data).
Keep the original records and backups on a controlled system. Do not put
personal information in event or image identifiers. Keep credentials, local
databases and `.streamlit/secrets.toml` outside Git. Treat uploaded records as
data sent to the hosting service. Use the local app for sensitive material.
The hosted app has no actuator connection.
