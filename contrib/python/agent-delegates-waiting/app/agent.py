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

"""ADK recipe: an agent that delegates waiting instead of polling.

The pattern: when a task needs time to pass or an external page to
change, the agent hands the wait to a backend, ends its turn, and
resumes from the delivered result — it never burns tokens in a
polling loop. The three tools below call whichever waiting backend
``WAITING_BACKEND`` selects (see ``app/backends.py``): a
Google-native backend (Cloud Tasks + Firestore + Cloud Scheduler)
or the hosted AgentCoffeeBreak service. The tool calls are identical
on both paths.
"""

import os

from google.adk.agents import Agent
from google.adk.tools import FunctionTool

from .backends import get_backend


def delegate_timer(in_seconds: float, note_to_future_self: str) -> dict:
    """Delegate a delay: the backend wakes the agent when it fires.

    Args:
        in_seconds: Delay in seconds from now.
        note_to_future_self: What the agent should do when it fires.
    Returns:
        The created job (job_id, status, fire time). End the turn
        after creating it; resume by reading the job with read_job.
    """
    return get_backend().create_timer(
        in_seconds=in_seconds, note=note_to_future_self
    )


def delegate_watch(url: str, match_text: str) -> dict:
    """Delegate a page watch: wake the agent when the page changes.

    Args:
        url: Public page or API URL to watch.
        match_text: Text whose appearance should trigger the wake-up.
    Returns:
        The created job (job_id, status). End the turn after
        creating it; resume by reading the job with read_job.
    """
    return get_backend().create_watch(url=url, match_text=match_text)


def read_job(job_id: str) -> dict:
    """Read a delegated job's status and delivered result."""
    return get_backend().get_job(job_id)


root_agent = Agent(
    name="agent_delegates_waiting",
    model=os.environ.get("MODEL_NAME", "gemini-3.7-flash"),
    description=(
        "An agent that delegates waiting — timers and page watches — "
        "to an interchangeable backend instead of polling."
    ),
    instruction=(
        "When a task requires waiting — a delay, a fixed time, or a "
        "change on an external page — delegate it with delegate_timer "
        "or delegate_watch and end the turn. Never poll in a loop. "
        "Resume by reading the job with read_job once its result has "
        "been delivered."
    ),
    tools=[
        FunctionTool(delegate_timer),
        FunctionTool(delegate_watch),
        FunctionTool(read_job),
    ],
)
