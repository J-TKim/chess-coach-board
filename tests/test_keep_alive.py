"""A player thinks longer than uvicorn keeps an idle connection open by itself. The board keeps it for minutes, so the next answer
goes over the same one, and a server with such connections still ends at once."""
from __future__ import annotations

import http.client
import subprocess
import sys
import threading
import time
from textwrap import dedent

import uvicorn

from server import config
from server.web import app as app_module


def test_both_ways_to_start_the_board_keep_idle_connections_open_for_minutes(monkeypatch, tmp_path):
    # Uvicorn replaces the logging handlers of the whole process, so this is one of its own. It starts no real server, leaves the
    # board's port and data alone, and the number in it stands nowhere else.
    monkeypatch.setenv("CHESS_DATA_DIR", str(tmp_path))
    probe = dedent("""
        from unittest.mock import patch

        import uvicorn
        from fastapi import FastAPI
        from scripts import run_web
        from server import config
        from server.web import runner

        def tell(server):
            server.started = True
            print(server.config.timeout_keep_alive)

        config.WEB_KEEP_ALIVE_SECONDS = 77
        runner.app_for_serving, runner.board_port_in_use = FastAPI, lambda host, port: False
        with patch.object(uvicorn.Server, "run", tell):
            run_web._serve(FastAPI())
            runner._serve()
    """)
    result = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True)
    assert result.stdout.split() == ["77", "77"], "the board of run_web.py and the one of the MCP server"
    assert config.WEB_KEEP_ALIVE_SECONDS == 15 * 60


def test_an_idle_connection_is_used_again_and_does_not_hold_up_the_end_of_the_server():
    server = uvicorn.Server(uvicorn.Config(
        app_module.create_app(), host="127.0.0.1", port=0, log_config=None, timeout_keep_alive=config.WEB_KEEP_ALIVE_SECONDS,
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    end = time.monotonic() + 20
    while not server.started and time.monotonic() < end:
        time.sleep(0.01)
    connection = http.client.HTTPConnection("127.0.0.1", server.servers[0].sockets[0].getsockname()[1], timeout=20)

    def ask():
        connection.request("GET", "/")
        answer = connection.getresponse()
        answer.read()
        return answer.status, connection.sock

    try:
        status, line = ask()
        assert status == 200 and line is not None, "the server leaves it open"
        assert ask() == (200, line)
    finally:
        begin = time.monotonic()
        server.should_exit = True
        thread.join(20)
    assert not thread.is_alive() and time.monotonic() - begin < 5
    assert line.recv(1) == b"", "it was open until the server closed it"
    connection.close()
