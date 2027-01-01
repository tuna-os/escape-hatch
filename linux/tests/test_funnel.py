"""The opt-in step counts (docs/funnel.md), against a local HTTP server."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from tunaos_media_writer import funnel, protocol
from tunaos_media_writer.flow import FileDestination, Flow, Source
from tunaos_media_writer.migrate import CONFIRM_WORD, BackupState, MigrateFlow, Offer, PlanResult, ScanResult

DOC = Path(__file__).resolve().parents[2] / "docs" / "funnel.md"


class Server(ThreadingHTTPServer):
    def __init__(self):
        self.requests = []  # (path, headers)

        class Handler(BaseHTTPRequestHandler):
            def do_GET(handler):
                self.requests.append((handler.path, dict(handler.headers)))
                handler.send_response(200)
                handler.end_headers()

            def log_message(*_args):
                pass

        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}/count"

    @property
    def names(self):
        return sorted(parse_qs(urlsplit(path).query)["p"][0].removeprefix("funnel/") for path, _ in self.requests)


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    httpd = Server()
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def choice(tmp_path):
    return str(tmp_path / "config" / "funnel")


def counting(choice, server):
    """A Funnel that the person said yes to, and the watch of both flows."""
    counts = funnel.Funnel(choice, server.url)
    counts.set_enabled(True)
    flow, migrate = Flow(), MigrateFlow()
    funnel.watch(counts, flow, migrate)
    return counts, flow, migrate


def write_a_file(flow):
    """The write flow as far as a saved file, with a download."""
    flow.step = type(flow.step).CHOOSE
    flow.choose(Source(label="x", save_name="x.iso", target_id="a:b:linux/amd64"))
    flow.start(FileDestination("/tmp/x.iso"))
    flow.on_progress(protocol.Progress(phase="download", current=1, total=2, unit="bytes", message=""))
    flow.on_progress(protocol.Progress(phase="unpack", current=1, total=2, unit="layers", message=""))
    flow.build_done(protocol.Done(path="/tmp/x.iso"))


def move(migrate, ok=True, compatible=True):
    offer = Offer(id="ohio", name="Ohio", description="", image_ref="ghcr.io/tuna-os/ohio:stable")
    migrate.probe_started()
    migrate.probed("ghcr.io/ublue-os/bluefin:stable", [offer])
    migrate.select(offer)
    migrate.scanned(ScanResult(compatible))
    migrate.planned(PlanResult("plan", True))
    if not compatible:
        return
    migrate.proceed()
    migrate.set_backup(BackupState.WAIVED)
    migrate.start(CONFIRM_WORD)
    migrate.finished(ok)


def test_off_by_default_and_nothing_is_sent(choice, server):
    counts = funnel.Funnel(choice, server.url)
    assert counts.should_ask and not counts.enabled
    flow, migrate = Flow(), MigrateFlow()
    funnel.watch(counts, flow, migrate)
    counts.send("app_open")
    write_a_file(flow)
    move(migrate)
    counts.wait()
    assert server.requests == []


def test_a_driven_flow_sends_each_step_once(choice, server):
    counts, flow, migrate = counting(choice, server)
    counts.send("app_open")
    write_a_file(flow)
    flow.start_over()
    write_a_file(flow)
    move(migrate)
    counts.wait()
    assert server.names == sorted([
        "app_open", "app_image_chosen", "app_download_started", "app_download_finished",
        "app_preflight_pass", "app_keep_chosen", "app_move_finished"])


def test_failed_check_and_failed_move(choice, server):
    counts, _flow, migrate = counting(choice, server)
    move(migrate, compatible=False)
    migrate.back()
    migrate.select(migrate.offers[0])
    migrate.scanned(ScanResult(True))
    migrate.planned(PlanResult("plan", True))
    migrate.proceed()
    migrate.set_backup(BackupState.WAIVED)
    migrate.start(CONFIRM_WORD)
    migrate.finished(False, "Error: x")
    counts.wait()
    assert {"app_preflight_fail", "app_move_failed"} <= set(server.names)


def test_a_choice_made_before_yes_is_not_replayed(choice, server):
    counts = funnel.Funnel(choice, server.url)
    flow = Flow()
    funnel.watch(counts, flow, MigrateFlow())
    flow.step = type(flow.step).CHOOSE
    flow.choose(Source(label="x", save_name="x.iso", target_id="a:b:linux/amd64"))
    counts.set_enabled(True)
    flow.not_allowed()  # any later change on the same page
    counts.wait()
    assert server.requests == []


def test_turning_it_off_stops_sending_and_is_stored(choice, server):
    counts = funnel.Funnel(choice, server.url)
    counts.set_enabled(True)
    counts.send("app_open")
    counts.wait()
    counts.set_enabled(False)
    counts.send("app_image_chosen")
    counts.wait()
    assert server.names == ["app_open"]
    again = funnel.Funnel(choice, server.url)
    assert not again.enabled and not again.should_ask
    assert Path(choice).read_text() == "no\n"


def test_the_choice_is_kept(choice, server):
    funnel.Funnel(choice, server.url).set_enabled(True)
    assert funnel.Funnel(choice, server.url).enabled


@pytest.mark.parametrize("content", [b"", b"YES please", b"\xff\xfe", None])
def test_an_unreadable_or_invalid_setting_is_off(choice, server, content):
    path = Path(choice)
    path.parent.mkdir()
    if content is None:
        path.mkdir()  # cannot be read as a file
    else:
        path.write_bytes(content)
    counts = funnel.Funnel(choice, server.url)
    assert not counts.enabled and not counts.should_ask


def test_the_request_carries_only_the_two_parameters(choice, server):
    counts = funnel.Funnel(choice, server.url)
    counts.set_enabled(True)
    counts.send("app_open")
    counts.wait()
    [(path, headers)] = server.requests
    assert path == "/count?p=funnel/app_open&e=true"
    assert headers["User-Agent"] == funnel.USER_AGENT
    assert set(headers) <= {"Host", "User-Agent", "Accept-Encoding", "Connection"}


def test_an_unknown_name_is_not_sent(choice, server):
    counts = funnel.Funnel(choice, server.url)
    counts.set_enabled(True)
    counts.send("app_open&q=secret")
    counts.wait()
    assert server.requests == []


def test_a_dead_endpoint_does_not_affect_the_flow(choice, server):
    server.shutdown()
    server.server_close()
    counts, flow, _migrate = counting(choice, server)
    write_a_file(flow)
    counts.wait()
    assert flow.step.value == "done"


def test_no_endpoint_never_asks_or_sends(choice):
    counts = funnel.Funnel(choice, "")
    assert not counts.should_ask
    counts.set_enabled(True)
    counts.send("app_open")
    counts.wait()


def test_the_docs_list_every_event():
    if not DOC.parent.is_dir():
        pytest.skip("no repository docs")
    text = DOC.read_text(encoding="utf-8")
    for name in funnel.EVENTS:
        assert f"`{name}`" in text
    assert all(name.startswith("app_") for name in funnel.EVENTS)
