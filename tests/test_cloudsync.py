"""Online dashboard mirror: signed button presses, login hash, push schedule, supervisor wiring."""
import hashlib
import hmac
import importlib.util
import json
from datetime import datetime
from pathlib import Path

from tradebot.cloudsync import CloudSync, auth_record, market_hours, setup, verify_command, ET

SECRET = "s" * 32
NONCE = "0b7c1d2e-1111-4222-8333-444455556666"


def signed(body: dict, secret: str = SECRET, nonce: str = NONCE) -> dict:
    payload = json.dumps({**body, "nonce": nonce})
    return {"nonce": nonce, "payload": payload, "sig": hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()}


def test_a_signed_fresh_command_is_accepted_once():
    seen = {}
    cmd = signed({"action": "pause", "ts": 1_000_000})
    assert verify_command(cmd, SECRET, 1_000_500, seen)[0] == 202
    assert verify_command(cmd, SECRET, 1_000_900, seen)[0] == 409          # replay refused


def test_wrong_secret_old_or_tampered_commands_are_refused():
    assert verify_command(signed({"action": "kill", "ts": 0}, secret="x" * 32), SECRET, 1, {})[0] == 401
    assert verify_command(signed({"action": "kill", "ts": 0}), SECRET, 11 * 60 * 1000, {})[0] == 408
    cmd = signed({"action": "pause", "ts": 5})
    cmd["payload"] = cmd["payload"].replace("pause", "kill")                  # changed after signing
    assert verify_command(cmd, SECRET, 5, {})[0] == 401
    cmd = signed({"action": "pause", "ts": 5})
    cmd["nonce"] = "ffffffff-1111-4222-8333-444455556666"                    # nonce swapped
    assert verify_command(cmd, SECRET, 5, {})[0] == 400


def test_login_hash_matches_pbkdf2_used_on_netlify():
    rec = auth_record("pw-123", salt=b"\x01" * 16, iterations=1000)
    assert rec["hash"] == hashlib.pbkdf2_hmac("sha256", b"pw-123", b"\x01" * 16, 1000, 32).hex()
    assert rec == {"salt": "01" * 16, "iter": 1000, "hash": rec["hash"]}


def test_sync_is_faster_in_market_hours():
    assert market_hours(datetime(2026, 12, 23, 10, 0, tzinfo=ET))
    assert not market_hours(datetime(2026, 12, 23, 20, 0, tzinfo=ET))
    assert not market_hours(datetime(2026, 12, 26, 10, 0, tzinfo=ET))       # Saturday


class FakeNet:
    def __init__(self, commands=()):
        self.calls, self.commands = [], list(commands)

    def __call__(self, method, url, body=None, headers=None, timeout=30):
        self.calls.append((method, url, body, headers))
        if url.endswith("/api/push"):
            out, self.commands = self.commands, []
            return 200, json.dumps({"commands": out}).encode()
        if url.endswith("/api/command"):
            return 202, b"{}"
        if url.endswith("/"):
            return 200, b"<html><head></head></html>"
        return 200, b'{"mode": "live"}'


def test_push_sends_data_runs_commands_and_reports_back():
    now = datetime(2026, 12, 23, 10, 0, tzinfo=ET).timestamp()
    net = FakeNet([signed({"action": "take", "arg": "SPY-1", "reason": "take from the dashboard (online)",
                           "ts": int(now * 1000)})])
    s = CloudSync("https://x.netlify.app", "tok", "pw", SECRET, http=net, clock=lambda: now, log=lambda m: None)
    s.step()
    first = net.calls[4]   # after the four local reads
    assert first[1] == "https://x.netlify.app/api/push" and first[3] == {"X-Push-Token": "tok"}
    assert set(first[2]) == {"state", "live", "spyday", "page", "auth"}
    assert "pw" not in json.dumps(first[2]["auth"])                           # only the hash goes up
    local = [c for c in net.calls if c[1].endswith("/api/command")][0]
    assert local[2] == {"secret": SECRET, "action": "take", "arg": "SPY-1", "reason": "take from the dashboard (online)"}
    report = net.calls[-1]
    assert report[2] == {"results": {NONCE: 202}}                            # result goes straight back
    net.calls.clear()
    s.step()                                                                  # nothing due 0 s later
    assert net.calls[0][2] == {}


def test_restarting_the_sync_keeps_logins_but_a_new_password_ends_them():
    a = CloudSync("https://x", "tok", "pw", SECRET, http=FakeNet(), log=lambda m: None).auth
    b = CloudSync("https://x", "tok", "pw", SECRET, http=FakeNet(), log=lambda m: None).auth
    c = CloudSync("https://x", "tok", "pw2", SECRET, http=FakeNet(), log=lambda m: None).auth
    assert a == b and a["hash"] != c["hash"]


def test_a_bad_signature_never_reaches_the_bot():
    now = 1_000.0
    net = FakeNet([signed({"action": "kill", "ts": int(now * 1000)}, secret="wrong" * 8)])
    s = CloudSync("https://x", "tok", "pw", SECRET, http=net, clock=lambda: now, log=lambda m: None)
    s.step()
    assert not [c for c in net.calls if c[1].endswith("/api/command")]
    assert net.calls[-1][2]["results"] == {NONCE: 401}


def test_setup_adds_keys_once_and_writes_only_the_hash(tmp_path):
    env, hf = tmp_path / ".env", tmp_path / "push_hash.mjs"
    env.write_text("WEBHOOK_SECRET=abc\n", encoding="utf-8")
    assert setup(env, "https://x.netlify.app/", hf) == ["CLOUD_URL", "CLOUD_PUSH_TOKEN", "CLOUD_VIEW_PASSWORD"]
    vals = dict(ln.split("=", 1) for ln in env.read_text().splitlines() if "=" in ln and not ln.startswith("#"))
    assert vals["WEBHOOK_SECRET"] == "abc" and vals["CLOUD_URL"] == "https://x.netlify.app"
    assert hashlib.sha256(vals["CLOUD_PUSH_TOKEN"].encode()).hexdigest() in hf.read_text()
    assert vals["CLOUD_PUSH_TOKEN"] not in hf.read_text()
    before = env.read_text()
    assert setup(env, "https://x.netlify.app", hf) == [] and env.read_text() == before   # keys kept


def test_supervisor_starts_cloud_sync_only_with_a_url(monkeypatch):
    spec = importlib.util.spec_from_file_location("run_forever", Path(__file__).parents[1] / "deploy" / "run_forever.py")
    rf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rf)
    monkeypatch.setattr(rf, "ROOT", Path("nonexistent-root"))
    monkeypatch.setenv("TRADEBOT_AUTOPILOTS", "")
    monkeypatch.setenv("TRADEBOT_TUNNEL", "")
    monkeypatch.delenv("CLOUD_URL", raising=False)
    assert [c.name for c in rf.build_children()] == ["daemon"]
    monkeypatch.setenv("CLOUD_URL", "https://x.netlify.app")
    assert [c.name for c in rf.build_children()] == ["daemon", "cloudsync"]
