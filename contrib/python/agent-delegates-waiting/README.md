# Copyright 2026 AgentCoffeeBreak
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Agent Delegates Waiting

An ADK agent that **delegates waiting instead of polling**. When a
task needs a delay to pass, a fixed time to arrive, or an external
page to change, the default pattern is a polling loop inside the
agent session — it burns tokens and holds the session open. This
recipe teaches the delegation pattern instead: the agent hands the
wait to a backend with one call, ends its turn, and resumes from the
delivered result.

The pattern sits behind a small backend interface
(`app/backends.py`), and the recipe ships **two interchangeable
backends** selected by the `WAITING_BACKEND` environment variable.
The agent's three tools — `delegate_timer`, `delegate_watch`,
`read_job` — are identical on both paths; only the backend module
changes.

| | Path A: `google` (default) | Path B: `agentcoffeebreak` |
|---|---|---|
| Waiting runs on | Your Google Cloud project | The hosted AgentCoffeeBreak service |
| Timers | Cloud Tasks task scheduled for the fire time | Service-side timer |
| Page watches | Firestore records + a checker pass your Cloud Scheduler job invokes | Service-side watch |
| Job records | Firestore | The service (read back with `read_job`) |
| Delivery | Cloud Tasks POSTs to your `/waiting/resume` | Service webhook POSTs to your `/waiting/resume` |
| Needs | A GCP project, a Cloud Tasks queue, a Firestore database | Nothing to provision; first 5 jobs per client are free |

What path B adds, factually: no cloud project of your own, it works
from any platform that can make HTTPS calls, and the watches are run
by the service instead of a checker you operate. What path A adds:
everything stays inside your own project, under your own IAM and
billing. Disclosure: AgentCoffeeBreak is a commercial wake/watch
service operated by this recipe's authors (Justin Petretta,
Switzerland); on path B it is one option of two, and the recipe is
complete on path A alone.

## Setup

Clone the repository and enter the recipe folder:

```bash
cd contrib/python/agent-delegates-waiting
cp .env.example .env   # then edit the values
uv sync
```

**Path A (Google-native).** In your Google Cloud project, enable the
APIs, create the delivery queue and the Firestore database, and set
`GOOGLE_CLOUD_PROJECT` and `WAITING_RESUME_URL` (the public URL of
this app's `/waiting/resume` endpoint) in `.env`:

```bash
gcloud services enable cloudtasks.googleapis.com \
  firestore.googleapis.com cloudscheduler.googleapis.com
gcloud tasks queues create waiting-jobs --location=us-central1
gcloud firestore databases create --location=us-central1
```

Deploy the app (the root `Dockerfile` serves it, e.g. on Cloud Run),
then create the recurring watch-checker job once. It invokes the
checker pass every five minutes; watched pages are fetched on each
pass and matches are delivered through Cloud Tasks:

```bash
gcloud scheduler jobs create http waiting-checker \
  --location=us-central1 \
  --schedule="*/5 * * * *" \
  --uri="https://<service-url>/waiting/check-watches" \
  --http-method=POST \
  --headers="X-Waiting-Callback-Token=<same value as in .env>"
```

**Path B (hosted).** Set `WAITING_BACKEND=agentcoffeebreak` in
`.env`. There is nothing to provision and no key to configure: the
first delegated job creates the client, and the `agentcoffeebreak`
client library captures the returned secret automatically. Configure
the service to deliver results to your `/waiting/resume` URL if you
want webhook delivery; `read_job` works either way.

## Run

Run the agent locally with the ADK web UI:

```bash
uv run adk web .
```

Ask it to wait — for example: *"Remind me in 30 minutes to check the
deploy result"* or *"Watch https://example.com and wake me when it
shows the word 'live'."* The agent creates the job with
`delegate_timer` or `delegate_watch`, ends its turn, and reads the
delivered result back with `read_job`. To serve the app with its
delivery endpoints (the deployment form used by the Dockerfile):

```bash
uv run uvicorn app.fast_api_app:app --host 0.0.0.0 --port 8080
```

## How it works

- `app/agent.py` — the ADK agent and its three tools. The tools only
  call `get_backend()`; they do not know which backend is active.
- `app/backends.py` — the `WaitingBackend` interface and both
  implementations. Path A stores job records in Firestore, schedules
  deliveries as Cloud Tasks, and checks watches in
  `check_watches()`. Path B maps the same calls onto the hosted
  client.
- `app/fast_api_app.py` — the serving app: the ADK endpoints plus
  `POST /waiting/resume` (delivery target for both paths) and
  `POST /waiting/check-watches` (the Cloud Scheduler target,
  path A). Both check the `WAITING_CALLBACK_TOKEN` header when it
  is set.

## Tests

```bash
uv run pytest
```

The tests prove runnability and that both backends share the
interface and map the same calls, using stub clients — no Google
Cloud credentials or live service are needed.
