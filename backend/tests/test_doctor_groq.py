import io
import json
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dev_server
from shared import bedrock
from shared.models import Fingerprint


@pytest.fixture
def finding(monkeypatch):
    issue = dict(package="demo", root="private-folder", ecosystem="python", severity="conflict",
                 title="Incompatible requirements", fix="Edit requirements.txt",
                 evidence=["requirements.txt → demo >=2", "parent → demo <2"])
    session = SimpleNamespace(status="complete", fingerprint=Fingerprint(python="Python 3.12.1"),
                              doctor={"issues":[issue, {"package":"private-other"}]})
    monkeypatch.setattr(dev_server, "get_session", lambda sid: session)
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    return issue


def test_selected_finding_sent_only_to_groq(monkeypatch, finding):
    def respond(req, timeout):
        assert req.full_url == "https://api.groq.com/openai/v1/chat/completions"
        assert req.get_header("Authorization") == "Bearer test-key"
        payload = json.loads(req.data)
        assert payload["model"] == bedrock.groq_model_id()
        context = json.loads(payload["messages"][1]["content"])
        assert context["detected_runtime"] == "3.12.1"
        assert context["evidence"] == finding["evidence"]
        assert "private-" not in str(payload)
        return io.BytesIO(b'{"choices":[{"message":{"content":"Review the parent version."}}]}')
    monkeypatch.setattr(urllib.request, "urlopen", respond)
    result = dev_server.resolve_conflict("test", 0, finding)
    assert result == {"answer":"Review the parent version."}


def test_stale_and_unconfigured(monkeypatch, finding):
    monkeypatch.delenv("GROQ_API_KEY")
    for index, issue in [(-1, finding), (0, {**finding, "fix":"changed"})]:
        with pytest.raises(HTTPException) as error:
            dev_server.resolve_conflict("test", index, issue)
        assert error.value.status_code == 409
    with pytest.raises(HTTPException) as error:
        dev_server.resolve_conflict("test", 0, finding)
    assert error.value.status_code == 503


def test_no_incomplete_answer_or_provider_fallback(monkeypatch, finding):
    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    def respond(req, timeout):
        return io.BytesIO(b'{"choices":[{"message":{"reasoning":"internal"}}]}')
    monkeypatch.setattr(urllib.request, "urlopen", respond)
    monkeypatch.setattr(bedrock, "_LAST_ERROR", None)
    with pytest.raises(HTTPException) as error:
        dev_server.resolve_conflict("test", 0, finding)
    assert error.value.status_code == 502
    assert "internal" not in error.value.detail
