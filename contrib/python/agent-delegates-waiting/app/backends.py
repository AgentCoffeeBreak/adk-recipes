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

"""Interchangeable waiting backends for the delegation pattern.

The recipe teaches one pattern — delegate the wait, end the turn,
resume from the delivered result — behind a small backend interface.
Two implementations ship with the recipe, selected with the
``WAITING_BACKEND`` environment variable:

- ``google`` (path A, default): a Google-native backend. Cloud Tasks
  delivers timer results at the scheduled time, Firestore holds the
  job records, and a Cloud Scheduler-driven checker pass runs the
  page watches. The agent's own service (this app, on Cloud Run)
  receives every delivery at ``/waiting/resume``.
- ``agentcoffeebreak`` (path B): the same three calls against the
  hosted AgentCoffeeBreak wake/watch service, for agents that run
  outside Google Cloud and cannot use Cloud Tasks / Scheduler.
  AgentCoffeeBreak is a commercial service operated by the recipe's
  authors; it is one option of two, not the subject of the recipe.

The agent-facing tools in ``app/agent.py`` are identical on both
paths; only this module changes. What path B adds, factually: it
needs no cloud project of your own (the waiting infrastructure is
hosted), it works from any platform that can make HTTPS calls, and
its watches are run by the service instead of a checker you operate.
What path A adds: everything stays inside your own Google Cloud
project, under your own IAM and billing.
"""

from __future__ import annotations

import json
import os
import secrets
from datetime import UTC, datetime, timedelta

# Job id prefixes keep the owning backend visible in every record.
GOOGLE_PREFIX = "g-"
ACB_PREFIX = "acb-"


def _now() -> datetime:
    return datetime.now(UTC)


def _job_id(prefix: str) -> str:
    return prefix + secrets.token_hex(8)


class WaitingBackend:
    """The calls every waiting backend provides.

    ``create_timer`` / ``create_watch`` hand a wait to the backend and
    return a job dict; ``get_job`` reads a job back. ``handle_delivery``
    is called by the app's ``/waiting/resume`` endpoint when a result
    arrives, and ``check_watches`` runs one watch-checking pass on
    backends that check pages themselves (path A); hosted backends
    override it with an explanation.
    """

    name = "base"

    def create_timer(self, in_seconds: float, note: str) -> dict:
        raise NotImplementedError

    def create_watch(self, url: str, match_text: str) -> dict:
        raise NotImplementedError

    def get_job(self, job_id: str) -> dict:
        raise NotImplementedError

    def handle_delivery(self, payload: dict) -> dict:
        return {"received": True}

    def check_watches(self) -> dict:
        return {"checked": 0, "matched": 0}


class GoogleWaitingBackend(WaitingBackend):
    """Path A — Cloud Tasks + Firestore + Cloud Scheduler.

    Timers: the job record goes to Firestore and a Cloud Task is
    scheduled for the fire time; Cloud Tasks POSTs the delivery to
    this app's ``/waiting/resume`` endpoint, which marks the record
    fired. Watches: the record waits in Firestore with status
    ``watching``; a Cloud Scheduler job (set up once, see README)
    POSTs ``/waiting/check-watches`` every few minutes, and each pass
    fetches the watched pages and enqueues an immediate delivery task
    for every match.
    """

    name = "google"

    def __init__(self) -> None:
        missing = [
            var
            for var in ("GOOGLE_CLOUD_PROJECT", "WAITING_RESUME_URL")
            if not os.environ.get(var)
        ]
        if missing:
            raise ValueError(
                "Google waiting backend selected but required "
                "environment variables are unset: " + ", ".join(missing)
            )
        self._project = os.environ["GOOGLE_CLOUD_PROJECT"]
        self._location = os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1")
        self._queue = os.environ.get("CLOUD_TASKS_QUEUE", "waiting-jobs")
        self._resume_url = os.environ["WAITING_RESUME_URL"]
        self._collection = os.environ.get(
            "FIRESTORE_COLLECTION", "waiting_jobs"
        )
        self._service_account = os.environ.get(
            "CLOUD_TASKS_SERVICE_ACCOUNT", ""
        )
        self._tasks = None
        self._db = None

    # Clients are built lazily: importing this module (and running the
    # runnability tests) must not require Google Cloud credentials.
    @property
    def tasks(self):
        if self._tasks is None:
            from google.cloud import tasks_v2

            self._tasks = tasks_v2.CloudTasksClient()
        return self._tasks

    @property
    def db(self):
        if self._db is None:
            from google.cloud import firestore

            self._db = firestore.Client(project=self._project)
        return self._db

    def _jobs(self):
        return self.db.collection(self._collection)

    def _enqueue_delivery(self, payload: dict, schedule_time=None) -> None:
        """Enqueue one Cloud Task that POSTs payload to /waiting/resume."""
        from google.cloud import tasks_v2
        from google.protobuf import timestamp_pb2

        headers = {"Content-Type": "application/json"}
        callback_token = os.environ.get("WAITING_CALLBACK_TOKEN")
        if callback_token:
            headers["X-Waiting-Callback-Token"] = callback_token
        http_request = tasks_v2.HttpRequest(
            http_method=tasks_v2.HttpMethod.POST,
            url=self._resume_url,
            headers=headers,
            body=json.dumps(payload).encode("utf-8"),
        )
        if self._service_account:
            http_request.oidc_token = tasks_v2.OidcToken(
                service_account_email=self._service_account
            )
        task = tasks_v2.Task(http_request=http_request)
        if schedule_time is not None:
            stamp = timestamp_pb2.Timestamp()
            stamp.FromDatetime(schedule_time)
            task.schedule_time = stamp
        parent = self.tasks.queue_path(
            self._project, self._location, self._queue
        )
        self.tasks.create_task(
            request=tasks_v2.CreateTaskRequest(parent=parent, task=task)
        )

    def create_timer(self, in_seconds: float, note: str) -> dict:
        fire_at = _now() + timedelta(seconds=in_seconds)
        job_id = _job_id(GOOGLE_PREFIX)
        record = {
            "job_id": job_id,
            "backend": self.name,
            "kind": "timer",
            "status": "scheduled",
            "note": note,
            "fires_at": fire_at.isoformat(),
        }
        self._jobs().document(job_id).set(record)
        self._enqueue_delivery(
            {"job_id": job_id, "kind": "timer", "note": note},
            schedule_time=fire_at,
        )
        return record

    def create_watch(self, url: str, match_text: str) -> dict:
        job_id = _job_id(GOOGLE_PREFIX)
        record = {
            "job_id": job_id,
            "backend": self.name,
            "kind": "watch",
            "status": "watching",
            "url": url,
            "match_text": match_text,
        }
        self._jobs().document(job_id).set(record)
        return record

    def get_job(self, job_id: str) -> dict:
        snap = self._jobs().document(job_id).get()
        if not snap.exists:
            return {"job_id": job_id, "backend": self.name, "status": "unknown"}
        return snap.to_dict()

    def handle_delivery(self, payload: dict) -> dict:
        job_id = payload.get("job_id", "")
        ref = self._jobs().document(job_id)
        if not ref.get().exists:
            return {"job_id": job_id, "status": "unknown"}
        ref.update(
            {
                "status": "fired",
                "result": payload,
                "delivered_at": _now().isoformat(),
            }
        )
        return {"job_id": job_id, "status": "fired"}

    def check_watches(self) -> dict:
        import httpx
        from google.cloud.firestore_v1.base_query import FieldFilter

        checked = 0
        matched = 0
        docs = (
            self._jobs()
            .where(filter=FieldFilter("status", "==", "watching"))
            .stream()
        )
        for doc in docs:
            record = doc.to_dict()
            checked += 1
            try:
                page = httpx.get(
                    record["url"], timeout=10.0, follow_redirects=True
                ).text
            except httpx.HTTPError:
                continue
            if record["match_text"] in page:
                matched += 1
                self._jobs().document(record["job_id"]).update(
                    {"status": "matched"}
                )
                self._enqueue_delivery(
                    {
                        "job_id": record["job_id"],
                        "kind": "watch",
                        "url": record["url"],
                        "match_text": record["match_text"],
                        "result": "match_text appeared on the watched page",
                    }
                )
        return {"checked": checked, "matched": matched}


class AgentCoffeeBreakBackend(WaitingBackend):
    """Path B — the hosted AgentCoffeeBreak wake/watch service.

    The service runs the timers and the watches itself and delivers
    results to this app's ``/waiting/resume`` webhook (or the agent
    reads them back with ``get_job``). No Google Cloud project is
    involved. Disclosure: AgentCoffeeBreak is a commercial service
    operated by the recipe's authors; the first 5 jobs per client are
    free and no signup is needed — the first call creates the client
    and the client library captures the returned secret automatically.
    """

    name = "agentcoffeebreak"

    def __init__(self) -> None:
        self._client = None

    @property
    def client(self):
        if self._client is None:
            from agentcoffeebreak import AgentCoffeeBreak

            kwargs = {"client_id": "recipe-adk-" + secrets.token_hex(4)}
            if os.environ.get("AGENTCOFFEEBREAK_BASE_URL"):
                kwargs["base_url"] = os.environ["AGENTCOFFEEBREAK_BASE_URL"]
            self._client = AgentCoffeeBreak(**kwargs)
        return self._client

    @staticmethod
    def _normalize(job: dict, kind: str) -> dict:
        out = dict(job)
        if "job_id" not in out and "id" in out:
            out["job_id"] = out["id"]
        out["backend"] = AgentCoffeeBreakBackend.name
        out.setdefault("kind", kind)
        return out

    def create_timer(self, in_seconds: float, note: str) -> dict:
        job = self.client.create_timer(in_seconds=in_seconds, message=note)
        return self._normalize(job, "timer")

    def create_watch(self, url: str, match_text: str) -> dict:
        job = self.client.create_watch(url=url, match_text=match_text)
        return self._normalize(job, "watch")

    def get_job(self, job_id: str) -> dict:
        return self._normalize(self.client.get_job(job_id), "job")

    def handle_delivery(self, payload: dict) -> dict:
        # The service is the job store on this path, so there is
        # nothing to write locally: the delivery is the wake-up, and
        # read_job stays authoritative via get_job.
        return {
            "received": True,
            "job_id": payload.get("job_id") or payload.get("id"),
        }

    def check_watches(self) -> dict:
        return {
            "checked": 0,
            "matched": 0,
            "note": (
                "The hosted service runs the watches itself; "
                "no checker pass is needed on this backend."
            ),
        }


_BACKEND = None


def get_backend() -> WaitingBackend:
    """Return the configured backend (WAITING_BACKEND, default google)."""
    global _BACKEND
    if _BACKEND is None:
        kind = os.environ.get("WAITING_BACKEND", "google").strip().lower()
        if kind in ("google", "gcp"):
            _BACKEND = GoogleWaitingBackend()
        elif kind in ("agentcoffeebreak", "acb"):
            _BACKEND = AgentCoffeeBreakBackend()
        else:
            raise ValueError(
                f"Unknown WAITING_BACKEND {kind!r}: use 'google' or "
                "'agentcoffeebreak'."
            )
    return _BACKEND
