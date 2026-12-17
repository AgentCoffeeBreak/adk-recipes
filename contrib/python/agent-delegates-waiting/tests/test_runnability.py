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

"""Runnability and backend tests for the agent-delegates-waiting recipe.

The backend tests use stub clients throughout: they prove that both
backends expose the same interface and map the same tool calls,
without needing Google Cloud credentials or a live service.
"""

import json


def test_agent_runnability() -> None:
    """Verify agent.py imports and defines root_agent."""
    import app.agent

    assert app.agent.root_agent is not None
    assert app.agent.root_agent.name == "agent_delegates_waiting"


def test_tools_present() -> None:
    """Verify the three delegation tools are registered."""
    import app.agent

    names = {tool.func.__name__ for tool in app.agent.root_agent.tools}
    assert names == {"delegate_timer", "delegate_watch", "read_job"}


def test_backends_share_the_interface() -> None:
    """Both backends provide the same five backend calls."""
    from app.backends import AgentCoffeeBreakBackend, GoogleWaitingBackend

    for cls in (GoogleWaitingBackend, AgentCoffeeBreakBackend):
        for method in (
            "create_timer",
            "create_watch",
            "get_job",
            "handle_delivery",
            "check_watches",
        ):
            assert callable(getattr(cls, method)), (cls, method)


def test_tools_route_through_the_selected_backend(monkeypatch) -> None:
    """The agent tools call the configured backend, nothing else."""
    import app.agent
    from app.backends import WaitingBackend

    class FakeBackend(WaitingBackend):
        name = "fake"

        def create_timer(self, in_seconds, note):
            return {"job_id": "fake-1", "in_seconds": in_seconds, "note": note}

        def create_watch(self, url, match_text):
            return {"job_id": "fake-2", "url": url, "match_text": match_text}

        def get_job(self, job_id):
            return {"job_id": job_id, "status": "fired"}

    def fake_backend_factory():
        return FakeBackend()

    monkeypatch.setattr(app.agent, "get_backend", fake_backend_factory)
    assert (
        app.agent.delegate_timer(60, "check the deploy")["job_id"] == "fake-1"
    )
    assert app.agent.delegate_watch("https://example.com", "live")[
        "job_id"
    ] == ("fake-2")
    assert app.agent.read_job("fake-1")["status"] == "fired"


def test_agentcoffeebreak_backend_maps_calls(monkeypatch) -> None:
    """Path B maps the shared calls onto the hosted client, unchanged."""
    from app.backends import AgentCoffeeBreakBackend

    calls = []

    class StubClient:
        def create_timer(self, in_seconds, message):
            calls.append(("timer", in_seconds, message))
            return {"id": "job-1", "status": "pending"}

        def create_watch(self, url, match_text):
            calls.append(("watch", url, match_text))
            return {"id": "job-2", "status": "watching"}

        def get_job(self, job_id):
            calls.append(("get", job_id))
            return {"id": job_id, "status": "fired", "result": "done"}

    backend = AgentCoffeeBreakBackend()
    backend._client = StubClient()

    timer = backend.create_timer(in_seconds=30, note="wake me")
    assert timer["job_id"] == "job-1"
    assert timer["backend"] == "agentcoffeebreak"
    watch = backend.create_watch(url="https://example.com", match_text="live")
    assert watch["job_id"] == "job-2"
    job = backend.get_job("job-1")
    assert job["status"] == "fired"
    assert calls == [
        ("timer", 30, "wake me"),
        ("watch", "https://example.com", "live"),
        ("get", "job-1"),
    ]


class _FakeDoc:
    def __init__(self, data):
        self._data = data
        self.exists = data is not None

    def to_dict(self):
        return dict(self._data)


class _FakeDocument:
    def __init__(self, store, job_id):
        self._store = store
        self._job_id = job_id

    def set(self, record):
        self._store[self._job_id] = dict(record)

    def get(self):
        return _FakeDoc(self._store.get(self._job_id))

    def update(self, fields):
        self._store[self._job_id].update(fields)


class _FakeCollection:
    def __init__(self):
        self.store = {}

    def document(self, job_id):
        return _FakeDocument(self.store, job_id)


class _FakeDb:
    def __init__(self, collection):
        self._collection = collection

    def collection(self, name):
        return self._collection


class _FakeTasks:
    def __init__(self):
        self.requests = []

    @staticmethod
    def queue_path(project, location, queue):
        return f"projects/{project}/locations/{location}/queues/{queue}"

    def create_task(self, request):
        self.requests.append(request)
        return request.task


def _google_backend(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "demo-project")
    monkeypatch.setenv(
        "WAITING_RESUME_URL", "https://example.run/waiting/resume"
    )
    from app.backends import GoogleWaitingBackend

    backend = GoogleWaitingBackend()
    backend._tasks = _FakeTasks()
    backend._db = _FakeDb(_FakeCollection())
    return backend


def test_google_backend_timer_schedules_a_task(monkeypatch) -> None:
    """Path A stores the record and schedules the delivery task."""
    backend = _google_backend(monkeypatch)

    record = backend.create_timer(in_seconds=1800, note="check the deploy")
    assert record["backend"] == "google"
    assert record["status"] == "scheduled"

    (request,) = backend._tasks.requests
    assert request.parent.endswith("/queues/waiting-jobs")
    task = request.task
    assert task.schedule_time is not None
    body = json.loads(task.http_request.body.decode("utf-8"))
    assert body == {
        "job_id": record["job_id"],
        "kind": "timer",
        "note": "check the deploy",
    }
    assert task.http_request.url == "https://example.run/waiting/resume"

    stored = backend.get_job(record["job_id"])
    assert stored["status"] == "scheduled"
    delivered = backend.handle_delivery(body)
    assert delivered["status"] == "fired"
    assert backend.get_job(record["job_id"])["status"] == "fired"


def test_google_backend_watch_waits_for_the_checker(monkeypatch) -> None:
    """Path A watches start as records; no task exists until a match."""
    backend = _google_backend(monkeypatch)

    record = backend.create_watch(url="https://example.com", match_text="live")
    assert record["status"] == "watching"
    assert backend._tasks.requests == []
