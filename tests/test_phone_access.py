"""Phone access: the shared "can a phone open the board, and where" state behind Settings → Phone
and the AI chat, plus the chat picking it up on phone questions."""
from __future__ import annotations

import ctypes
import re
import struct
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import claude_bridge
from server import config
from server.config import _command_output, _neighbour_table
from server.web import app as app_module
from server.web import pairing


@pytest.fixture
def net(monkeypatch, tmp_path):
    """A computer on Wi-Fi at 192.168.1.20 serving on port 8765; tests set the saved/bound hosts.
    Its own data folder, so the pairing key the endpoint saves never lands in the real one."""
    monkeypatch.setattr(config, "WEB_PORT", 8765)
    monkeypatch.setattr(config, "lan_ip", lambda: "192.168.1.20")
    monkeypatch.setattr(config, "WEB_HOST", "127.0.0.1")
    monkeypatch.setattr(config, "WEB_BOUND_HOST", "127.0.0.1")
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(pairing, "_token", None)
    return monkeypatch


def test_off_reports_the_address_it_would_have(net):
    st = config.phone_access()
    assert st == {"active": False, "enabled": False, "restart_needed": False,
                  "url": "http://192.168.1.20:8765", "port": 8765, "interface": None, "vpn": False}


def test_saved_but_not_restarted_needs_a_restart(net):
    net.setattr(config, "WEB_HOST", "0.0.0.0")  # just saved in Settings; still bound to loopback
    st = config.phone_access()
    assert st["enabled"] and not st["active"] and st["restart_needed"]
    assert st["url"] == "http://192.168.1.20:8765"
    # What works *right now* is still loopback-only.
    assert config.board_url() == "http://127.0.0.1:8765"
    assert config.lan_board_url() is None


def test_active_after_restart(net):
    net.setattr(config, "WEB_HOST", "0.0.0.0")
    net.setattr(config, "WEB_BOUND_HOST", "0.0.0.0")
    st = config.phone_access()
    assert st["active"] and st["enabled"] and not st["restart_needed"]
    assert st["url"] == "http://192.168.1.20:8765"
    assert config.board_url() == "http://127.0.0.1:8765"


def test_no_network_address(net):
    net.setattr(config, "lan_ip", lambda: None)
    net.setattr(config, "WEB_HOST", "0.0.0.0")
    net.setattr(config, "WEB_BOUND_HOST", "0.0.0.0")
    st = config.phone_access()
    assert st["active"] and st["url"] is None


def test_phone_access_endpoint(net):
    net.setattr(config, "WEB_HOST", "0.0.0.0")
    net.setattr(config, "WEB_BOUND_HOST", "0.0.0.0")
    body = TestClient(app_module.create_app()).get("/api/phone-access").json()
    assert body["active"] is True and body["address"] == "http://192.168.1.20:8765"
    # This computer gets the pairing link the QR code encodes; see tests/test_pairing.py.
    assert body["url"].startswith("http://192.168.1.20:8765/?pair=")


@pytest.mark.parametrize("q", [
    "how do I use this on my phone?",
    "can I open it on my iPad",
    "what IP address do I type?",
    "does it work on another device?",
    "how do I see this on mobile",
    "my phone won't load it, could it be the firewall or my VPN?",
])
def test_phone_questions_count_as_app_questions(q):
    assert claude_bridge._looks_like_app_question(q)


@pytest.mark.parametrize("q", [
    "why is this move bad?",
    "what should I play here?",
    "is the knight better on e5 than d4?",
    # The chat panel invites "Ask Coach…", so the coach's name is no sign of an app question.
    "Coach, why is Nf3 bad?",
    "my coach says I should castle early",
])
def test_chess_questions_do_not(q):
    assert not claude_bridge._looks_like_app_question(q)


def _prompt(question):
    return claude_bridge._compose_prompt(question, None, None, None, None, None)


def test_chat_gives_the_exact_address_when_on(net):
    net.setattr(config, "WEB_HOST", "0.0.0.0")
    net.setattr(config, "WEB_BOUND_HOST", "0.0.0.0")
    p = _prompt("how do I use this on my phone?")
    assert "PHONE ACCESS RIGHT NOW: ON" in p
    assert "http://192.168.1.20:8765" in p
    assert "stay on with the app running" in p
    assert ("When the user asks how to use it on their phone, tell them to scan the QR code and mention that "
            "this computer has to stay on with the app running") in claude_bridge._phone_access_facts()
    assert "a phone that is not remembered must scan the code first" in claude_bridge._phone_access_facts()
    assert "address alone is refused" not in p
    # The pairing key is kept across restarts, so the chat must not say otherwise.
    assert "stays paired when the app restarts" in p
    assert "restarting the app means scanning again" not in p


def test_chat_explains_how_to_turn_it_on_when_off(net):
    p = _prompt("how do I use this on my phone?")
    assert "PHONE ACCESS RIGHT NOW: OFF" in p
    assert 'open Settings → Phone, turn on "Allow other devices on my network to connect", restart the app' in p
    assert "http://192.168.1.20:8765" in p
    assert "scan the QR code with a phone" in p and "a phone that is not remembered must scan the code first" in p
    assert "address alone is refused" not in p


def test_chat_mentions_restart_when_pending(net):
    net.setattr(config, "WEB_HOST", "0.0.0.0")
    p = _prompt("how do I use this on my phone?")
    assert "after restarting, open Settings → Phone and scan the QR code (the board will be at http://192.168.1.20:8765)" in p


def test_chat_knows_the_connection_troubleshooting(net):
    # Same list as the "Problems connecting?" section of the Phone tab.
    p = _prompt("my phone can't connect, why?")
    for hint in ("same Wi-Fi", "guest", "firewall", "router", "VPN", "Not secure"):
        assert hint in p, hint
    for hint in ("Remember phones on this network", "any browser", "Private Wi-Fi Address", "change of the router",
                 "still on", "scan once more"):
        assert hint in claude_bridge._APP_HELP, hint


def test_the_app_help_only_names_controls_the_page_has():
    # The help once still described a mode switch and a Games panel that were long gone.
    frontend = Path(config.PROJECT_ROOT) / "frontend"
    page = "".join((frontend / name).read_text(encoding="utf-8") for name in ("index.html", "main.js", "training.js"))
    labels = set(re.findall(r'"([^"]+)"', claude_bridge._APP_HELP)) - {"Not secure"}  # the browser's own label
    assert len(labels) > 20
    assert sorted(label for label in labels if label not in page) == []


def test_the_app_help_names_every_exercise():
    frontend = Path(config.PROJECT_ROOT) / "frontend"
    training = (frontend / "training.js").read_text(encoding="utf-8")
    page = (frontend / "index.html").read_text(encoding="utf-8")
    exercises = training.split("export const exercises = [", 1)[1].split("];", 1)[0]
    names = set(re.findall(r'title:\s*"([^"]+)"', exercises))
    for button in ("pz-mode-storm", "pz-mode-books"):
        body = page.split(f'id="{button}"', 1)[1].split("</button>", 1)[0]
        names.add(re.search(r"<strong>([^<]+)</strong>", body).group(1))
    assert len(names) >= 8
    assert sorted(name for name in names if f'"{name}"' not in claude_bridge._APP_HELP) == []


def test_the_app_help_says_when_a_goal_is_smaller():
    assert "The goal is 10 cards a day per exercise, or fewer if there are not enough cards." in claude_bridge._APP_HELP


def test_the_app_help_knows_where_back_to_the_game_leads():
    # To the move where the trying began, which need not be a mistake (tests/js/coach_note.mjs).
    assert '"Back to the game" returns to where you left it.' in claude_bridge._APP_HELP


def test_pure_chess_question_gets_no_phone_facts(net):
    assert "PHONE ACCESS" not in _prompt("why is this move bad?")


def test_phone_facts_never_break_the_prompt(net):
    def boom():
        raise RuntimeError("no network")
    net.setattr(config, "phone_access", boom)
    assert "PHONE ACCESS" not in _prompt("how do I use this on my phone?")


# --- Which address the QR code shows: the default-route interface's, never a VPN tunnel's ---------
# The route and interface listings below are faked.

DARWIN_LO0 = (
    "lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384\n"
    "\toptions=1203<RXCSUM,TXCSUM,TXSTATUS,SW_TIMESTAMP>\n"
    "\tinet 127.0.0.1 netmask 0xff000000\n"
    "\tinet6 ::1 prefixlen 128 \n"
)
DARWIN_EN0 = (
    "en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
    "\tether 02:00:00:00:00:01\n"
    "\tinet 192.168.1.20 netmask 0xffffff00 broadcast 192.168.1.255\n"
    "\tmedia: autoselect\n"
    "\tstatus: active\n"
)
# macOS keeps some of its own tunnels up with only an IPv6 link-local address; those are not a VPN.
DARWIN_UTUN0 = (
    "utun0: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1500\n"
    "\tinet6 fe80::1%utun0 prefixlen 64 scopeid 0x12 \n"
)
DARWIN_UTUN8 = (
    "utun8: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1500\n"
    "\tinet 10.8.0.2 --> 10.8.0.2 netmask 0xffffff00\n"
)


def _darwin_route(interface):
    """`route -n get default`. A VPN that adds 0/1 + 128/1 leaves this on en0."""
    return (
        "   route to: default\n"
        "destination: default\n"
        "       mask: default\n"
        "    gateway: 192.168.1.1\n"
        f"  interface: {interface}\n"
        "      flags: <UP,GATEWAY,DONE,STATIC,PRCLONING,GLOBAL>\n"
        " recvpipe  sendpipe  ssthresh  rtt,msec    rttvar  hopcount      mtu     expire\n"
        "       0         0         0         0         0         0      1500         0 \n"
    )


LINUX_ROUTE = "default via 192.168.1.1 dev wlp2s0 proto dhcp src 192.168.1.20 metric 600 \n"
LINUX_ADDR = (
    "1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever preferred_lft forever\n"
    "3: wlp2s0    inet 192.168.1.20/24 brd 192.168.1.255 scope global dynamic wlp2s0\\       valid_lft 85879sec preferred_lft 85879sec\n"
    "4: docker0    inet 172.17.0.1/16 brd 172.17.255.255 scope global docker0\\       valid_lft forever preferred_lft forever\n"
    "6: eth0.10@eth0    inet 192.168.10.5/24 brd 192.168.10.255 scope global eth0.10\\       valid_lft forever preferred_lft forever\n"
    "7: wg0    inet 10.8.0.2/24 scope global wg0\\       valid_lft forever preferred_lft forever\n"
)


def _windows_route_print(on_link="On-link"):
    """`route print -4` while an OpenVPN-style VPN adds 0/1 + 128/1; only the numbers are parsed."""
    return f"""===========================================================================
Interface List
 18...00 ff 3c 5e 7d 11 ......TAP-Windows Adapter V9
  7...02 00 00 00 00 01 ......Intel(R) Wi-Fi 6 AX201 160MHz
  1...........................Software Loopback Interface 1
===========================================================================

IPv4 Route Table
===========================================================================
Active Routes:
Network Destination        Netmask          Gateway       Interface  Metric
          0.0.0.0          0.0.0.0      192.168.1.1     192.168.1.20     35
          0.0.0.0        128.0.0.0         10.8.0.1         10.8.0.2    257
         10.8.0.0    255.255.255.0         {on_link}          10.8.0.2    257
        127.0.0.0        255.0.0.0         {on_link}         127.0.0.1    331
        128.0.0.0        128.0.0.0         10.8.0.1         10.8.0.2    257
      192.168.1.0    255.255.255.0         {on_link}      192.168.1.20    291
===========================================================================
Persistent Routes:
  Network Address          Netmask  Gateway Address  Metric
          0.0.0.0          0.0.0.0      192.168.1.1  Default
===========================================================================
"""


def _no_probe():
    raise AssertionError("fell back to the UDP probe")


def _on(monkeypatch, platform, outputs):
    """Pretend to be `platform`, whose network commands print `outputs` (keyed by argv)."""
    monkeypatch.setattr(config.sys, "platform", platform)
    monkeypatch.setattr(config, "_command_output", lambda *argv: outputs[argv])
    monkeypatch.setattr(config, "_probe_lan_ip", _no_probe)


def _mac(monkeypatch, default_interface, *ifconfig):
    _on(monkeypatch, "darwin", {
        ("route", "-n", "get", "default"): _darwin_route(default_interface),
        ("ifconfig",): "".join(ifconfig),
    })


@pytest.fixture
def board(monkeypatch, tmp_path):
    """Network access on, bound to every interface, with lan_ip() reading the faked network, and its
    own data folder for the pairing key."""
    monkeypatch.setattr(config, "WEB_PORT", 8765)
    monkeypatch.setattr(config, "WEB_HOST", "0.0.0.0")
    monkeypatch.setattr(config, "WEB_BOUND_HOST", "0.0.0.0")
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(pairing, "_token", None)
    return monkeypatch


def test_a_vpn_taking_0_1_leaves_the_qr_on_the_wifi_address(monkeypatch):
    # The reported bug: the VPN's 0/1 route caught the UDP probe, so the QR showed the tunnel's
    # 10.8.0.2. The default route still goes through en0, and the probe is no longer asked.
    _mac(monkeypatch, "en0", DARWIN_LO0, DARWIN_EN0, DARWIN_UTUN0, DARWIN_UTUN8)
    assert config.lan_ip() == "192.168.1.20"
    assert config.lan_addresses() == {"192.168.1.20"}


def test_no_vpn(monkeypatch):
    _mac(monkeypatch, "en0", DARWIN_LO0, DARWIN_EN0, DARWIN_UTUN0)
    assert config.lan_ip() == "192.168.1.20"
    assert config.lan_addresses() == {"192.168.1.20"}


def test_a_vpn_that_takes_the_default_route_itself_is_skipped(monkeypatch):
    _mac(monkeypatch, "utun8", DARWIN_LO0, DARWIN_EN0, DARWIN_UTUN8)
    assert config.lan_ip() == "192.168.1.20"


def test_only_a_tunnel_gives_no_wifi_address(monkeypatch):
    # A phone on the Wi-Fi can't reach a tunnel address, so there is no address to show.
    _mac(monkeypatch, "utun8", DARWIN_LO0, DARWIN_UTUN0, DARWIN_UTUN8)
    assert config.lan_ip() is None
    assert config.lan_addresses() == set()


def test_linux_reads_ip_route_and_ip_addr(monkeypatch):
    _on(monkeypatch, "linux", {
        ("ip", "-4", "route", "show", "default"): LINUX_ROUTE,
        ("ip", "-o", "-4", "addr", "show"): LINUX_ADDR,
    })
    assert config.lan_ip() == "192.168.1.20"
    # Every non-tunnel interface is this computer; wg0 is the VPN and lo is loopback.
    assert config.lan_addresses() == {"192.168.1.20", "172.17.0.1", "192.168.10.5"}


@pytest.mark.parametrize("on_link", ["On-link", "Auf Verbindung"])
def test_windows_reads_the_default_route_from_route_print(monkeypatch, on_link):
    # The gateway column is translated (and can be two words); only the numeric columns are read.
    _on(monkeypatch, "win32", {("route", "print", "-4"): _windows_route_print(on_link)})
    assert config.lan_ip() == "192.168.1.20"
    # route print names no interfaces, so a tunnel can't be told apart: both are this computer's.
    assert config.lan_addresses() == {"192.168.1.20", "10.8.0.2"}


def _raises(error):
    def run(*argv):
        raise error
    return run


@pytest.mark.parametrize("platform, command_output", [
    pytest.param("darwin", _raises(FileNotFoundError("ifconfig")), id="command-missing"),
    pytest.param("linux", _raises(subprocess.TimeoutExpired("ip", 3)), id="command-timeout"),
    pytest.param("win32", _raises(PermissionError("route")), id="command-refused"),
    pytest.param("darwin", lambda *argv: "", id="no-default-route"),
    pytest.param("freebsd14", _raises(AssertionError("no reader for this platform")), id="other-platform"),
])
def test_enumeration_failure_falls_back_to_the_udp_probe(monkeypatch, platform, command_output):
    monkeypatch.setattr(config.sys, "platform", platform)
    monkeypatch.setattr(config, "_command_output", command_output)
    monkeypatch.setattr(config, "_probe_lan_ip", lambda: "192.168.1.77")
    assert config.lan_ip() == "192.168.1.77"
    assert config.lan_addresses() == set()


def test_the_network_is_read_once_per_interval(monkeypatch):
    # _is_own_host() asks on every request from the phone; one read serves a burst of them.
    reads = []

    def read():
        reads.append(1)
        return [("en0", "192.168.1.20")], [("en0", "192.168.1.20")]

    monkeypatch.setattr(config, "_read_network", read)
    for _ in range(5):
        assert config.lan_ip() == "192.168.1.20"
        assert config.lan_addresses() == {"192.168.1.20"}
    assert len(reads) == 1
    monkeypatch.setattr(config, "_NETWORK_CACHE", (time.monotonic() - config._NETWORK_CHECK_INTERVAL, [], []))
    assert config.lan_ip() == "192.168.1.20"
    assert len(reads) == 2


def test_a_read_as_slow_as_the_interval_holds_up_only_the_first_phone_request(monkeypatch):
    # route hangs until its 3 s timeout, as long as the interval, and the read falls back to the
    # UDP probe. That fallback is kept for a whole interval from when the read ended, so the phone's
    # later requests don't wait for route again. The clock is faked: nothing sleeps.
    clock = [0.0]
    reads = []

    def hangs_until_the_timeout():
        reads.append(clock[0])
        clock[0] += config._NETWORK_CHECK_INTERVAL
        return [], []

    monkeypatch.setattr(config, "time", types.SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(config, "_read_network", hangs_until_the_timeout)
    monkeypatch.setattr(config, "_probe_lan_ip", lambda: "192.168.1.20")
    monkeypatch.setattr(config, "WEB_HOST", "0.0.0.0")
    monkeypatch.setattr(config, "WEB_BOUND_HOST", "0.0.0.0")
    monkeypatch.setattr(pairing, "_token", "test-key")
    phone = TestClient(
        app_module.create_app(), client=("192.168.1.50", 50000), base_url="http://192.168.1.20:8765",
        follow_redirects=False,
    )
    assert phone.get("/?pair=test-key").status_code == 303
    for _ in range(3):
        assert phone.get("/api/app-config").status_code == 200
    assert reads == [0.0]


def test_a_real_network_command_is_refused_and_fails_the_test(_no_network_commands):
    # Even past conftest's fake, route/ifconfig/ip never start: the attempt is refused and recorded,
    # and conftest fails any test that made one. Cleared here once it is checked.
    with pytest.raises(FileNotFoundError):
        subprocess.run(["route", "-n", "get", "default"], capture_output=True, timeout=3)
    assert _no_network_commands == [("route", "-n", "get", "default")]
    _no_network_commands.clear()


def test_phone_access_names_the_interface_and_the_vpn(board):
    _mac(board, "en0", DARWIN_LO0, DARWIN_EN0, DARWIN_UTUN0, DARWIN_UTUN8)
    st = config.phone_access()
    assert st["url"] == "http://192.168.1.20:8765"
    assert st["interface"] == "en0" and st["vpn"] is True


def test_phone_access_without_a_vpn(board):
    _mac(board, "en0", DARWIN_LO0, DARWIN_EN0, DARWIN_UTUN0)
    st = config.phone_access()
    assert st["interface"] == "en0" and st["vpn"] is False


def test_phone_access_with_only_a_tunnel_has_no_address_but_reports_the_vpn(board):
    _mac(board, "utun8", DARWIN_LO0, DARWIN_UTUN8)
    st = config.phone_access()
    assert st["active"] and st["url"] is None
    assert st["interface"] is None and st["vpn"] is True


def test_phone_access_on_windows_names_no_interface(board):
    _on(board, "win32", {("route", "print", "-4"): _windows_route_print()})
    st = config.phone_access()
    assert st["url"] == "http://192.168.1.20:8765"
    assert st["interface"] is None and st["vpn"] is False


def test_phone_access_names_the_interface_of_a_specific_bind(board):
    # Bound to one address (CHESS_WEB_HOST), the QR shows that address, so name its interface.
    board.setattr(config, "WEB_HOST", "192.168.10.5")
    board.setattr(config, "WEB_BOUND_HOST", "192.168.10.5")
    _on(board, "linux", {
        ("ip", "-4", "route", "show", "default"): LINUX_ROUTE,
        ("ip", "-o", "-4", "addr", "show"): LINUX_ADDR,
    })
    st = config.phone_access()
    assert st["url"] == "http://192.168.10.5:8765"
    assert st["interface"] == "eth0.10" and st["vpn"] is True


def test_phone_access_endpoint_carries_the_interface_and_the_vpn(board):
    board.setattr(config, "_read_network", lambda: (
        [("en0", "192.168.1.20")], [("en0", "192.168.1.20"), ("utun8", "10.8.0.2")]))
    body = TestClient(app_module.create_app()).get("/api/phone-access").json()
    assert body["address"] == "http://192.168.1.20:8765"
    assert body["interface"] == "en0" and body["vpn"] is True


GATEWAY = "192.168.1.1"
ROUTER = "00:00:5e:00:53:01"
DARWIN_DEFAULT = ("route", "-n", "get", "default")
LINUX_DEFAULT = ("ip", "-4", "route", "show", "default")
WINDOWS_DEFAULT = ("route", "print", "-4")


def test_nonzero_exit_keeps_interface_addresses(monkeypatch):
    outputs = {
        DARWIN_DEFAULT: (1, ""),
        ("ifconfig",): (0, DARWIN_EN0),
    }

    def run(argv, check=False, **kwargs):
        result = subprocess.CompletedProcess(argv, *outputs[argv])
        if check:
            result.check_returncode()
        return result

    monkeypatch.setattr(config.sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(config, "_command_output", _command_output)
    assert config.lan_addresses() == {"192.168.1.20"}


@pytest.mark.parametrize("platform, command, output", [
    ("linux", ("ip", "neigh", "show"), "192.168.1.1 dev wlp3s0 lladdr 00:00:5e:00:53:01 REACHABLE"),
    ("win32", ("arp", "-a"), "\nInterface: 192.168.1.20 --- 0x5\n  Internetadresse Physische Adresse Typ\n"
                            "  192.168.1.1    00-00-5E-00-53-01    dynamisch\n"),
])
def test_hardware_address_is_normalized_and_read_again(monkeypatch, platform, command, output):
    argv = (*command, GATEWAY)
    outputs = {argv: output}
    _on(monkeypatch, platform, outputs)
    assert config.hardware_address(GATEWAY) == ROUTER
    outputs[argv] = ""
    assert config.hardware_address(GATEWAY) is None


@pytest.mark.parametrize("platform, command, output", [
    ("linux", ("ip", "neigh", "show"), "192.168.1.1 dev wlp3s0 FAILED"),
    ("linux", ("ip", "neigh", "show"), "192.168.1.1 dev wlp3s0 lladdr 00:00:5e:00:53:01 FAILED"),
    ("linux", ("ip", "neigh", "show"), "192.168.1.1 dev wlp3s0 lladdr 00:00:5e:00:53:001 STALE"),
    ("win32", ("arp", "-a"), "Keine ARP-Einträge gefunden."),
    ("win32", ("arp", "-a"), "  192.168.1.10  00-00-5e-00-53-01 dynamic"),
])
def test_only_a_complete_entry_for_this_ip_counts(monkeypatch, platform, command, output):
    _on(monkeypatch, platform, {(*command, GATEWAY): output})
    assert config.hardware_address(GATEWAY) is None


@pytest.mark.parametrize("platform, command, route", [
    ("darwin", DARWIN_DEFAULT, _darwin_route("en0")),
    ("linux", LINUX_DEFAULT, LINUX_ROUTE + "default via 10.8.0.1 dev tun0 metric 900\n"),
    ("win32", WINDOWS_DEFAULT, "0.0.0.0 0.0.0.0 10.8.0.1 10.8.0.2 105\n" + _windows_route_print()),
])
def test_router_is_the_current_default_gateway(monkeypatch, platform, command, route):
    outputs = {command: route}
    _on(monkeypatch, platform, outputs)
    monkeypatch.setattr(config, "hardware_address", {GATEWAY: ROUTER}.__getitem__)
    assert config.router_address() == ROUTER
    outputs[command] = ""
    assert config.router_address() is None


@pytest.mark.parametrize("platform, command, route", [
    ("darwin", DARWIN_DEFAULT, _darwin_route("utun8")),
    ("darwin", DARWIN_DEFAULT, _darwin_route("en0").replace(GATEWAY, "link#5")),
    ("linux", LINUX_DEFAULT, "default dev tun0 metric 10\n" + LINUX_ROUTE),
    ("linux", LINUX_DEFAULT, "default via 10.8.0.1 dev wg0\n" + LINUX_ROUTE),
    ("linux", LINUX_DEFAULT, "default dev eth0\n" + LINUX_ROUTE),
    ("win32", WINDOWS_DEFAULT, "0.0.0.0 0.0.0.0 On-link 10.8.0.2 5\n" + _windows_route_print()),
    ("win32", WINDOWS_DEFAULT, _windows_route_print() + "0.0.0.0 0.0.0.0 Auf Verbindung 10.8.0.2 5\n"),
])
def test_no_neighbour_lookup_for_tunnels_or_missing_gateways(monkeypatch, platform, command, route):
    _on(monkeypatch, platform, {command: route})
    assert config.router_address() is None


@pytest.mark.parametrize("platform, error", [
    ("darwin", FileNotFoundError()), ("linux", subprocess.TimeoutExpired("ip", 3)),
    ("win32", subprocess.CalledProcessError(1, "arp")), ("freebsd14", AssertionError("no reader")),
])
def test_unavailable_commands_give_no_addresses(monkeypatch, platform, error):
    monkeypatch.setattr(config.sys, "platform", platform)
    monkeypatch.setattr(config, "_command_output", _raises(error))
    if platform != "darwin":
        assert config.hardware_address(GATEWAY) is None
    assert config.router_address() is None


def test_the_network_guard_also_refuses_arp(_no_network_commands, monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", _raises(AssertionError("arp got past the guard")))
    with pytest.raises(FileNotFoundError):
        subprocess.run(["arp", "-a", GATEWAY])
    assert _no_network_commands == [("arp", "-a", GATEWAY)]
    _no_network_commands.clear()


def test_the_network_guard_refuses_the_neighbour_table(_no_network_commands, monkeypatch):
    monkeypatch.setattr(ctypes, "CDLL", _raises(AssertionError("sysctl got past the guard")))
    with pytest.raises(OSError):
        config._neighbour_table()
    assert _no_network_commands == [("_neighbour_table",)]
    _no_network_commands.clear()


@pytest.mark.skipif(sys.platform != "darwin", reason="the neighbour table uses macOS route messages")
def test_mac_neighbour_table_messages():
    table = memoryview(_neighbour_table())
    offset = 0
    while offset + 92 <= len(table):
        size, version, _, _, flags, parts = struct.unpack_from("HBBHii", table, offset)
        assert 100 <= size <= len(table) - offset
        assert version == 5
        assert flags & 0x400
        assert parts & 1
        assert 8 <= table[offset + 92] <= size - 92
        assert table[offset + 93] == 2
        offset += size
    assert offset == len(table)


def test_mac_skips_an_incomplete_entry_for_the_same_phone(monkeypatch, neighbour_entry):
    _on(monkeypatch, "darwin", {})
    phone = "192.168.1.50"
    device = "00:00:5e:00:53:50"
    table = neighbour_entry(phone, "") + neighbour_entry(phone, device, b"en1")
    monkeypatch.setattr(config, "_neighbour_table", lambda: table)
    assert config.hardware_address(phone) == device


def test_mac_reads_the_latest_table_for_the_requested_ip(monkeypatch, neighbour_entry):
    _on(monkeypatch, "darwin", {})
    phone = "192.168.1.50"
    device = "00:00:5e:00:53:50"
    table = neighbour_entry(GATEWAY, ROUTER, b"") + neighbour_entry(phone, device)
    monkeypatch.setattr(config, "_neighbour_table", lambda: table)
    assert config.hardware_address(phone) == device
    assert config.hardware_address(GATEWAY) == ROUTER
    assert config.hardware_address("192.168.1.51") is None
    table = b""
    assert config.hardware_address(phone) is None
    monkeypatch.setattr(config, "_neighbour_table", _raises(OSError("sysctl")))
    assert config.hardware_address(GATEWAY) is None


def test_mac_rejects_incomplete_or_malformed_messages(monkeypatch, neighbour_entry):
    _on(monkeypatch, "darwin", {})
    valid = neighbour_entry(GATEWAY, ROUTER)
    link = 92 + 16
    monkeypatch.setattr(config, "_neighbour_table", lambda: table)
    for table in (neighbour_entry(GATEWAY, ""), valid[:91], valid[:-1], valid[:link + 13]):
        assert config.hardware_address(GATEWAY) is None
    for offset, value in [
        (0, 0), (0, 91), (2, 4), (12, 1), (12, 2), (92, 0), (92, 255), (93, 10),
        (link, 10), (link, 255), (link + 1, 2), (link + 5, 19), (link + 6, 5),
    ]:
        damaged = bytearray(valid)
        damaged[offset] = value
        table = bytes(damaged)
        assert config.hardware_address(GATEWAY) is None, offset


@pytest.mark.parametrize("address", ["02:00:00:00:00:00", "00:00:00:00:00:00"])
@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
def test_stand_ins_are_not_hardware_addresses(monkeypatch, neighbour_entry, platform, address):
    _on(monkeypatch, platform, {
        ("ip", "neigh", "show", GATEWAY): f"{GATEWAY} dev wlp3s0 lladdr {address} REACHABLE",
        ("arp", "-a", GATEWAY): f"  {GATEWAY}  {address.replace(':', '-')} dynamic",
    })
    monkeypatch.setattr(config, "_neighbour_table", lambda: neighbour_entry(GATEWAY, address))
    assert config.hardware_address(GATEWAY) is None
