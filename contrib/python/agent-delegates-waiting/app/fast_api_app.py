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

"""FastAPI serving entry point (used by the recipe Dockerfile).

Besides the ADK agent endpoints, the app exposes the two delivery
endpoints of the waiting pattern:

- ``POST /waiting/resume`` — the delivery target. On path A, Cloud
  Tasks POSTs here when a timer fires or a watch matches; on path B,
  the AgentCoffeeBreak service POSTs its webhook here. A production
  deployment would start a new agent session from the delivery; the
  recipe records it through the backend so ``read_job`` reflects it.
- ``POST /waiting/check-watches`` — one watch-checking pass, invoked
  on a schedule by Cloud Scheduler (path A only; path B's service
  runs the watches itself).

Both endpoints check the shared ``WAITING_CALLBACK_TOKEN`` header
when that variable is set; leave it unset only for local runs.
"""

import os

from fastapi import FastAPI, HTTPException, Request
from google.adk.cli.fast_api import get_fast_api_app

from .backends import get_backend

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

app: FastAPI = get_fast_api_app(
    agents_dir=AGENT_DIR,
    web=True,
)


def _check_callback_token(request: Request) -> None:
    expected = os.environ.get("WAITING_CALLBACK_TOKEN")
    if expected and request.headers.get("x-waiting-callback-token") != expected:
        raise HTTPException(status_code=403, detail="bad callback token")


@app.post("/waiting/resume")
async def waiting_resume(request: Request) -> dict:
    """Receive a delivered waiting result from the active backend."""
    _check_callback_token(request)
    payload = await request.json()
    return get_backend().handle_delivery(payload)


@app.post("/waiting/check-watches")
async def waiting_check_watches(request: Request) -> dict:
    """Run one watch-checking pass (Cloud Scheduler target, path A)."""
    _check_callback_token(request)
    return get_backend().check_watches()
