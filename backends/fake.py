"""Deterministic in-memory fake backend for tests and local dry runs.

No network, no sleeping.  Settings (all optional):

    {
        "model": "fake-model",          # default model to hand out
        "models": ["fake-model", ...],  # what list_models() reports
        "replies": ["first", ...],      # str, list (in order) or dict prompt->reply
        "total_tokens": 42,             # int or list (in order) per finished turn
    }

Every finished turn yields an assistant text message, a usage event with
``total_tokens`` and a finished status event; ``RunHandle.wait()`` returns the
same usage in ``RunResult.usage`` / ``RunResult.total_tokens``.
"""

from __future__ import annotations

import os
import threading
from typing import Any, Callable, Iterator

from .base import (
    ChatSummary,
    ModelInfo,
    RunResult,
    StreamMessage,
    Usage,
    assistant_text_message,
)
from .registry import register_backend

DEFAULT_FAKE_MODEL = "fake-model"
DEFAULT_FAKE_TOKENS = 42
DEFAULT_CONTEXT_LIMIT = 128_000
_EPOCH = "2026-01-01T00:00:00Z"


def _normalize_fake_question(raw: Any, index: int) -> dict[str, Any]:
    if isinstance(raw, str):
        raw = {"question": raw}
    if not isinstance(raw, dict):
        raw = {"question": "Choose an option"}
    form_id = str(raw.get("id") or f"frm-fake-{index}")
    title = str(raw.get("title") or "Question")
    if isinstance(raw.get("fields"), list):
        raw_fields = [dict(field) for field in raw["fields"] if isinstance(field, dict)]
    else:
        options = []
        for opt in raw.get("options") or []:
            if isinstance(opt, dict):
                label = str(opt.get("label") or opt.get("value") or "").strip()
                value = str(opt.get("value") or label).strip()
                entry = {"value": value or label, "label": label or value}
                if opt.get("description"):
                    entry["description"] = str(opt["description"])
            else:
                text = str(opt).strip()
                entry = {"value": text, "label": text}
            if entry["value"]:
                options.append(entry)
        multiple = bool(raw.get("multiple"))
        raw_fields = [
            {
                "key": str(raw.get("key") or "q0"),
                "type": "multiselect" if multiple else "string",
                "title": str(raw.get("header") or raw.get("title") or "Question"),
                "description": str(raw.get("question") or raw.get("text") or ""),
                "options": options,
                "custom": bool(raw.get("custom", True)),
                "required": bool(raw.get("required", True)),
                "multiple": multiple,
            }
        ]
    fields: list[dict[str, Any]] = []
    for position, field in enumerate(raw_fields):
        field = dict(field)
        field.setdefault("key", f"q{position}")
        field.setdefault("type", "multiselect" if field.get("multiple") else "string")
        field.setdefault("title", field["key"])
        field.setdefault("description", "")
        field.setdefault("options", [])
        field.setdefault("custom", field["type"] == "string" and not field["options"])
        field.setdefault("required", True)
        field.setdefault("multiple", field["type"] == "multiselect")
        fields.append(field)
    return {"id": form_id, "session_id": "", "title": title, "fields": fields, "classic": False}


class _FakeRun:
    def __init__(
        self,
        backend: "FakeBackend",
        agent_id: str,
        prompt: str,
        reply: str,
        model: str,
        total_tokens: int,
        question: dict[str, Any] | None = None,
    ) -> None:
        self._backend = backend
        self.agent_id = agent_id
        self.prompt = prompt
        self.model = model
        self.reply = reply
        self._total_tokens = max(0, int(total_tokens))
        self.id = backend._next_run_id()
        self._pending_question = question
        self._status = "running" if question is not None else "finished"
        self._cancelled = False
        self._answered = threading.Event()
        if question is None:
            self._answered.set()
        self.answers: dict[str, Any] | None = None
        self._usage = Usage(
            total_tokens=self._total_tokens,
            context_tokens=None,
            context_limit=DEFAULT_CONTEXT_LIMIT,
        )

    @property
    def status(self) -> str:
        return self._status

    @property
    def total_tokens(self) -> int:
        return self._total_tokens if self._status == "finished" else 0

    @property
    def pending_question(self) -> dict[str, Any] | None:
        if self._pending_question is None:
            return None
        return {
            **self._pending_question,
            "fields": [dict(field) for field in self._pending_question.get("fields", [])],
        }

    def answer_question(self, form_id: str, answers: dict[str, Any]) -> dict[str, Any]:
        if self._pending_question is None:
            raise RuntimeError("no pending question")
        if not form_id or str(self._pending_question.get("id") or "") != str(form_id):
            raise RuntimeError(f"question form {form_id} is not pending")
        if not isinstance(answers, dict) or not answers:
            raise ValueError("answers must be a non-empty object")
        for field in self._pending_question.get("fields", []):
            key = field.get("key")
            title = field.get("title") or key
            value = answers.get(key)
            if value is None or value == "":
                if field.get("required", True):
                    raise ValueError(f"answer for {title} is required")
                continue
            ftype = field.get("type") or "string"
            options = field.get("options") or []
            allowed = set()
            for option in options:
                allowed.add(str(option.get("value", "")))
                allowed.add(str(option.get("label", "")))
            if ftype == "multiselect":
                if not isinstance(value, list):
                    raise ValueError(f"answer for {title} must be a list")
                if not value and field.get("required", True):
                    raise ValueError(f"answer for {title} is required")
                if options and not field.get("custom") and any(str(item) not in allowed for item in value):
                    raise ValueError(f"invalid option for {title}")
            elif ftype == "boolean":
                if not isinstance(value, bool):
                    raise ValueError(f"answer for {title} must be true or false")
            elif ftype in ("number", "integer"):
                try:
                    float(value)
                except (TypeError, ValueError):
                    raise ValueError(f"answer for {title} must be a number") from None
            elif options and not field.get("custom") and str(value) not in allowed:
                raise ValueError(f"invalid option for {title}: {value}")
        self.answers = dict(answers)
        self._pending_question = None
        self._status = "finished"
        self._answered.set()
        return dict(answers)

    def messages(self) -> Iterator[Any]:
        if self._cancelled:
            yield StreamMessage(type="status", status="cancelled")
            return
        if self._pending_question is not None:
            self._answered.wait()
        if self._cancelled:
            yield StreamMessage(type="status", status="cancelled")
            return
        yield assistant_text_message(self.reply)
        yield StreamMessage(type="usage", usage=Usage(
            total_tokens=self._total_tokens,
            context_tokens=None,
            context_limit=DEFAULT_CONTEXT_LIMIT,
        ))
        yield StreamMessage(type="status", status="finished")

    def wait(self) -> RunResult:
        if self._status == "finished":
            return RunResult(status="finished", usage=self._usage)
        if self._status == "cancelled":
            return RunResult(status="cancelled", usage=None)
        return RunResult(status=self._status, usage=None)

    def cancel(self) -> None:
        if self._status == "finished":
            return
        self._cancelled = True
        self._status = "cancelled"
        self._pending_question = None
        self._answered.set()

    def text(self) -> str:
        return self.reply


class _FakeAgent:
    def __init__(
        self,
        backend: "FakeBackend",
        agent_id: str,
        cwd: str,
        model: str,
        *,
        name: str | None = None,
        mcp_servers: Any = None,
    ) -> None:
        self._backend = backend
        self.agent_id = agent_id
        self.cwd = cwd
        self.model = model
        self.name = name
        self.mcp_servers = mcp_servers
        self._history: list[Any] = []
        self.last_run: _FakeRun | None = None

    def send(
        self,
        prompt: str,
        *,
        model: str | None = None,
        on_delta: Callable[[Any], Any] | None = None,
    ) -> _FakeRun:
        del on_delta
        text = str(prompt)
        reply = self._backend._next_reply(text)
        total_tokens = self._backend._next_tokens()
        use_model = (model or self.model or self._backend.default_model() or DEFAULT_FAKE_MODEL).strip()
        self.model = use_model
        question = self._backend._next_question()
        run = _FakeRun(
            self._backend,
            self.agent_id,
            text,
            reply,
            use_model,
            total_tokens,
            question=question,
        )
        self.last_run = run
        self._history.append(StreamMessage(type="user", text=text))
        self._history.append(assistant_text_message(reply))
        return run

    def list_messages(self) -> list[Any]:
        return list(self._history)

    def close(self) -> None:
        return


@register_backend("fake")
class FakeBackend:
    id = "fake"
    label = "Fake"
    credential_fields: list[dict[str, Any]] = []

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cwd = ""
        self._connected = False
        self._closed = False
        self._model = DEFAULT_FAKE_MODEL
        self._models: list[ModelInfo] = [self._model_info(DEFAULT_FAKE_MODEL)]
        self._replies: Any = None
        self._reply_index = 0
        self._question_script: list[Any] = []
        self._question_index = 0
        self._question_counter = 0
        self._token_script: list[int] = []
        self._token_index = 0
        self._token_fixed = DEFAULT_FAKE_TOKENS
        self._agents: dict[str, _FakeAgent] = {}
        self._agent_names: dict[str, str | None] = {}
        self._agent_counter = 0
        self._run_counter = 0

    @staticmethod
    def _model_info(value: Any) -> ModelInfo:
        if isinstance(value, dict):
            mid = str(value.get("id") or value.get("model") or "").strip()
            if not mid:
                mid = DEFAULT_FAKE_MODEL
            display = value.get("display_name") or value.get("name") or mid
            try:
                limit = int(value.get("context_limit")) if value.get("context_limit") is not None else DEFAULT_CONTEXT_LIMIT
            except (TypeError, ValueError):
                limit = DEFAULT_CONTEXT_LIMIT
            return ModelInfo(id=mid, display_name=str(display), context_limit=limit)
        text = str(value).strip() or DEFAULT_FAKE_MODEL
        return ModelInfo(id=text, display_name=text, context_limit=DEFAULT_CONTEXT_LIMIT)

    def configure(self, settings: dict[str, Any]) -> None:
        settings = settings or {}
        model = settings.get("model") or settings.get("default_model")
        if isinstance(model, str) and model.strip():
            self._model = model.strip()
        models = settings.get("models")
        if isinstance(models, (list, tuple)) and models:
            self._models = [self._model_info(item) for item in models]
            if not any(info.id == self._model for info in self._models):
                self._model = self._models[0].id
        elif not self._models:
            self._models = [self._model_info(self._model)]

        replies = settings.get("replies", settings.get("reply"))
        if isinstance(replies, (str, list, tuple, dict)):
            self._replies = replies
            self._reply_index = 0

        questions = settings.get("questions", settings.get("question"))
        if isinstance(questions, (list, tuple)):
            self._question_script = [item for item in questions if item]
        elif questions:
            self._question_script = [questions]
        else:
            self._question_script = []
        self._question_index = 0

        tokens = settings.get("total_tokens", settings.get("tokens_per_turn", settings.get("tokens")))
        if isinstance(tokens, (list, tuple)):
            parsed: list[int] = []
            for value in tokens:
                try:
                    parsed.append(max(0, int(value)))
                except (TypeError, ValueError):
                    continue
            if parsed:
                self._token_script = parsed
                self._token_index = 0
        elif tokens is not None and not isinstance(tokens, bool):
            try:
                self._token_fixed = max(0, int(tokens))
            except (TypeError, ValueError):
                pass

    def validate(self, credentials: Any = None) -> str | None:
        del credentials
        return None

    def default_model(self) -> str:
        return self._model

    def connect(self, cwd: str, *, no_settings: bool = False) -> None:
        del no_settings
        self._cwd = os.path.abspath(cwd)
        self._connected = True
        self._closed = False

    def close(self) -> None:
        self._connected = False
        self._closed = True

    def set_cwd(self, cwd: str) -> None:
        self._cwd = os.path.abspath(cwd)

    def list_chats(self, cwd: str, *, include_archived: bool = False) -> list[ChatSummary]:
        del include_archived
        root = os.path.abspath(cwd)
        out: list[ChatSummary] = []
        for agent_id, agent in self._agents.items():
            if agent.cwd != root:
                continue
            out.append(
                ChatSummary(
                    agent_id=agent_id,
                    name=self._agent_names.get(agent_id),
                    summary=self._agent_names.get(agent_id),
                    status="finished",
                    last_modified=_EPOCH,
                    created_at=_EPOCH,
                )
            )
        return out

    def list_models(self) -> list[ModelInfo]:
        return list(self._models)

    def create(
        self,
        cwd: str,
        *,
        name: str | None = None,
        model: str,
        mcp_servers: Any = None,
        credentials: Any = None,
    ) -> Any:
        del credentials
        root = os.path.abspath(cwd)
        with self._lock:
            while True:
                self._agent_counter += 1
                agent_id = f"fake-{self._agent_counter}"
                if agent_id not in self._agents:
                    break
            use_model = (model or self._model or DEFAULT_FAKE_MODEL).strip()
            agent = _FakeAgent(
                self, agent_id, root, use_model, name=name, mcp_servers=mcp_servers
            )
            self._agents[agent_id] = agent
            self._agent_names[agent_id] = name
            return agent

    def resume(
        self,
        cwd: str,
        agent_id: str,
        *,
        model: str,
        mcp_servers: Any = None,
        credentials: Any = None,
    ) -> Any:
        del credentials
        root = os.path.abspath(cwd)
        key = str(agent_id)
        with self._lock:
            agent = self._agents.get(key)
            if agent is None:
                use_model = (model or self._model or DEFAULT_FAKE_MODEL).strip()
                agent = _FakeAgent(
                    self, key, root, use_model, mcp_servers=mcp_servers
                )
                self._agents[key] = agent
                self._agent_names.setdefault(key, None)
            else:
                if isinstance(model, str) and model.strip():
                    agent.model = model.strip()
                if mcp_servers is not None:
                    agent.mcp_servers = mcp_servers
            return agent

    def delete(self, cwd: str, agent_id: str) -> None:
        del cwd
        key = str(agent_id)
        with self._lock:
            agent = self._agents.pop(key, None)
            self._agent_names.pop(key, None)
        if agent is not None:
            agent.close()

    def cancel_runs(self, cwd: str, agent_id: str) -> int:
        del cwd
        agent = self._agents.get(str(agent_id))
        if agent is None or agent.last_run is None:
            return 0
        run = agent.last_run
        if run.status == "running":
            run.cancel()
            return 1
        return 0

    def supports_cursor_import(self) -> bool:
        return False

    # -- internals ------------------------------------------------------

    def _next_run_id(self) -> str:
        with self._lock:
            self._run_counter += 1
            return f"fake-run-{self._run_counter}"

    def _next_reply(self, prompt: str) -> str:
        with self._lock:
            replies = self._replies
            if isinstance(replies, dict):
                value = replies.get(prompt)
                if value is not None:
                    return str(value)
            elif isinstance(replies, (list, tuple)) and replies:
                index = min(self._reply_index, len(replies) - 1)
                self._reply_index += 1
                return str(replies[index])
            elif isinstance(replies, str) and replies:
                return replies
        return f"fake reply: {prompt}"

    def _next_question(self) -> dict[str, Any] | None:
        with self._lock:
            if self._question_index >= len(self._question_script):
                return None
            raw = self._question_script[self._question_index]
            self._question_index += 1
            self._question_counter += 1
            return _normalize_fake_question(raw, self._question_counter)

    def _next_tokens(self) -> int:
        with self._lock:
            if self._token_script:
                index = min(self._token_index, len(self._token_script) - 1)
                self._token_index += 1
                return self._token_script[index]
            return self._token_fixed
