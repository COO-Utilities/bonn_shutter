"""Unit tests for bonn_shutter.BonnShutterController.

No hardware is needed: the socket and serial layers are replaced with mocks.
Tests marked ``xfail(strict=True)`` document known bugs in the current code;
they will start failing (XPASS) once the bug is fixed, as a reminder to drop
the marker.
"""
import copy
import socket
from types import SimpleNamespace
from unittest import mock

import pytest
import serial

import bonn_shutter
from bonn_shutter import BonnShutterCommands, BonnShutterController


# --------------------------------------------------------------------------
# Fixtures and helpers
# --------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    """Keep the base-class log file out of the repo and reset shared state.

    ``BonnShutterController.state`` is a class attribute, so it is shared by
    every instance; restore it after each test so tests stay independent.
    """
    monkeypatch.chdir(tmp_path)
    saved = copy.deepcopy(BonnShutterController.state)
    yield
    BonnShutterController.state.clear()
    BonnShutterController.state.update(saved)


@pytest.fixture
def ctrl():
    """A fresh, unconnected controller."""
    return BonnShutterController()


def _socket_replies(*replies):
    """Return a recv side_effect that yields each reply in turn, as bytes."""
    return [r.encode() for r in replies]


@pytest.fixture
def rj45(ctrl):
    """A controller that looks connected over RJ45 with a mock socket."""
    ctrl.socket = mock.MagicMock(spec=socket.socket)
    ctrl.state['connection_type'] = 'rj45'
    ctrl.state['is_connected'] = True
    ctrl._set_connected(True)
    return ctrl


@pytest.fixture
def usb(ctrl):
    """A controller that looks connected over USB with a mock serial port."""
    ctrl.dev = mock.MagicMock(spec=serial.Serial)
    ctrl.state['connection_type'] = 'usb'
    ctrl.state['is_connected'] = True
    ctrl._set_connected(True)
    return ctrl


def _port(device, manufacturer):
    return SimpleNamespace(device=device, manufacturer=manufacturer)


# --------------------------------------------------------------------------
# Construction and command constants
# --------------------------------------------------------------------------

def test_initial_attributes(ctrl):
    assert ctrl.socket is None
    assert ctrl.dev is None
    assert ctrl.host is None
    assert ctrl.port is None
    assert ctrl.device_path is None
    assert ctrl.timeout == 5
    assert ctrl.ftdi_ports == []
    assert ctrl.is_connected() is False
    assert ctrl.state['is_connected'] is False
    assert ctrl.state['connection_type'] is None


def test_command_constants():
    assert BonnShutterController.Cmds is BonnShutterCommands
    assert BonnShutterCommands.OPEN == "os"
    assert BonnShutterCommands.CLOSE == "cs"
    assert BonnShutterCommands.SHUTTER_IN_APERTURE == "ss"
    assert BonnShutterCommands.CHECK_STATUS == "sv"


@pytest.mark.xfail(strict=True, reason="state is a class attribute shared by all instances")
def test_instances_do_not_share_state():
    a = BonnShutterController()
    b = BonnShutterController()
    a.state['is_open'] = True
    assert b.state['is_open'] is False


@pytest.mark.parametrize("method, args", [
    ("close_loop", ()),
    ("is_loop_closed", ()),
    ("home", ()),
    ("is_homed", ()),
    ("get_pos", ()),
    ("set_pos", (1,)),
    ("get_limits", ()),
])
def test_unsupported_motion_methods_raise(ctrl, method, args):
    with pytest.raises(NotImplementedError):
        getattr(ctrl, method)(*args)


# --------------------------------------------------------------------------
# list_devices
# --------------------------------------------------------------------------

def test_list_devices_returns_only_ftdi(ctrl):
    ports = [
        _port("/dev/ttyUSB0", "FTDI"),
        _port("/dev/ttyACM0", "Arduino"),
        _port("/dev/ttyS0", None),
        _port("/dev/ttyUSB1", "FTDI Ltd"),
    ]
    with mock.patch.object(bonn_shutter.serial.tools.list_ports, "comports",
                           return_value=ports):
        assert ctrl.list_devices() == ["/dev/ttyUSB0", "/dev/ttyUSB1"]


def test_list_devices_none_found(ctrl):
    with mock.patch.object(bonn_shutter.serial.tools.list_ports, "comports",
                           return_value=[]):
        assert ctrl.list_devices() == []


@pytest.mark.xfail(strict=True, reason="list_devices appends without clearing ftdi_ports")
def test_list_devices_repeat_call_has_no_duplicates(ctrl):
    with mock.patch.object(bonn_shutter.serial.tools.list_ports, "comports",
                           return_value=[_port("/dev/ttyUSB0", "FTDI")]):
        ctrl.list_devices()
        assert ctrl.list_devices() == ["/dev/ttyUSB0"]


# --------------------------------------------------------------------------
# set_connection
# --------------------------------------------------------------------------

def test_set_connection_invalid_type(ctrl):
    assert ctrl.set_connection("bluetooth") is False
    assert ctrl.state['connection_type'] is None


def test_set_connection_rj45(ctrl):
    assert ctrl.set_connection("rj45", host="10.0.0.1", port=10012) is True
    assert ctrl.host == "10.0.0.1"
    assert ctrl.port == 10012
    assert ctrl.state['connection_type'] == "rj45"


@pytest.mark.parametrize("host, port", [(None, 10012), ("10.0.0.1", None), (None, None)])
def test_set_connection_rj45_missing_params(ctrl, host, port):
    assert ctrl.set_connection("rj45", host=host, port=port) is False
    assert ctrl.state['connection_type'] is None


def test_set_connection_usb_with_path_strips_whitespace(ctrl):
    assert ctrl.set_connection("usb", device_path=" /dev/ttyUSB0\n") is True
    assert ctrl.device_path == "/dev/ttyUSB0"
    assert ctrl.state['connection_type'] == "usb"


def test_set_connection_usb_autodetect(ctrl):
    with mock.patch.object(bonn_shutter.serial.tools.list_ports, "comports",
                           return_value=[_port("/dev/ttyUSB3", "FTDI")]):
        assert ctrl.set_connection("usb") is True
    assert ctrl.ftdi_ports == ["/dev/ttyUSB3"]
    assert ctrl.device_path is None
    assert ctrl.state['connection_type'] == "usb"


def test_set_connection_usb_autodetect_none_found(ctrl):
    with mock.patch.object(bonn_shutter.serial.tools.list_ports, "comports",
                           return_value=[]):
        assert ctrl.set_connection("usb") is False
    assert ctrl.state['connection_type'] is None


# --------------------------------------------------------------------------
# connect / disconnect
# --------------------------------------------------------------------------

def test_connect_rj45(ctrl):
    ctrl.set_connection("rj45", host="10.0.0.1", port=10012)
    with mock.patch.object(bonn_shutter.socket, "socket") as sock_cls:
        assert ctrl.connect() is True
    sock = sock_cls.return_value
    sock_cls.assert_called_once_with(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout.assert_called_once_with(5)
    sock.connect.assert_called_once_with(("10.0.0.1", 10012))
    assert ctrl.socket is sock
    assert ctrl.is_connected() is True
    assert ctrl.state['is_connected'] is True


def test_connect_rj45_failure(ctrl):
    ctrl.set_connection("rj45", host="10.0.0.1", port=10012)
    with mock.patch.object(bonn_shutter.socket, "socket") as sock_cls:
        sock_cls.return_value.connect.side_effect = socket.error("refused")
        assert ctrl.connect() is False
    assert ctrl.is_connected() is False
    assert "Could not connect to 10.0.0.1:10012" in ctrl.status_string


def test_connect_without_connection_type_does_not_connect(ctrl):
    # Documents current behaviour: with no connection type set, connect()
    # skips both branches and still reports success.
    assert ctrl.connect() is True
    assert ctrl.socket is None and ctrl.dev is None


def test_connect_usb_autodetect_uses_first_ftdi_port(ctrl):
    ports = [_port("/dev/ttyUSB0", "FTDI"), _port("/dev/ttyUSB1", "FTDI")]
    with mock.patch.object(bonn_shutter.serial.tools.list_ports, "comports",
                           return_value=ports), \
            mock.patch.object(bonn_shutter.serial, "Serial") as serial_cls:
        ctrl.set_connection("usb")
        assert ctrl.connect() is True
    serial_cls.assert_called_once_with(port="/dev/ttyUSB0", baudrate=19200, bytesize=8,
                                       stopbits=1, parity=serial.PARITY_NONE)
    dev = serial_cls.return_value
    dev.reset_input_buffer.assert_called_once()
    dev.reset_output_buffer.assert_called_once()
    assert ctrl.dev is dev
    assert ctrl.is_connected() is True


def test_connect_usb_serial_failure(ctrl):
    ctrl.set_connection("usb", device_path="/dev/ttyUSB9")
    with mock.patch.object(bonn_shutter.serial, "Serial",
                           side_effect=serial.SerialException("no such port")):
        assert not ctrl.connect()
    assert ctrl.is_connected() is False
    assert "/dev/ttyUSB9" in ctrl.status_string


@pytest.mark.xfail(strict=True,
                   reason="connect() returns None for an explicit USB device_path "
                          "and never calls _set_connected(True)")
def test_connect_usb_with_device_path(ctrl):
    ctrl.set_connection("usb", device_path="/dev/ttyUSB0")
    with mock.patch.object(bonn_shutter.serial, "Serial"):
        assert ctrl.connect() is True
    assert ctrl.is_connected() is True


def test_disconnect_closes_socket_and_serial(ctrl):
    sock = ctrl.socket = mock.MagicMock()
    dev = ctrl.dev = mock.MagicMock()
    ctrl.state['is_connected'] = True
    ctrl._set_connected(True)

    assert ctrl.disconnect() is True
    sock.close.assert_called_once()
    dev.close.assert_called_once()
    assert ctrl.socket is None and ctrl.dev is None
    assert ctrl.is_connected() is False
    assert ctrl.state['is_connected'] is False


def test_disconnect_when_not_connected(ctrl):
    assert ctrl.disconnect() is True


def test_disconnect_close_error(rj45):
    rj45.socket.close.side_effect = OSError("boom")
    assert rj45.disconnect() is False


# --------------------------------------------------------------------------
# _send_command
# --------------------------------------------------------------------------

def test_send_command_not_connected_raises(ctrl):
    with pytest.raises(ConnectionError):
        ctrl._send_command("os")


def test_send_command_rj45(rj45):
    assert rj45._send_command("ex 500") is True
    rj45.socket.sendall.assert_called_once_with(b"ex 500\r")


def test_send_command_usb(usb):
    assert usb._send_command("os") is True
    usb.dev.write.assert_called_once_with(b"os\r")


def test_send_command_write_error(rj45):
    rj45.socket.sendall.side_effect = OSError("broken pipe")
    assert rj45._send_command("os") is False


@pytest.mark.parametrize("conn_type", [None, "carrier-pigeon"])
def test_send_command_bad_connection_type(rj45, conn_type):
    rj45.state['connection_type'] = conn_type
    assert rj45._send_command("os") is False
    rj45.socket.sendall.assert_not_called()


# --------------------------------------------------------------------------
# Reading replies
# --------------------------------------------------------------------------

def test_read_reply_not_connected(ctrl):
    assert ctrl._read_reply() is None
    assert ctrl.status_string == "Device is not connected"


def test_read_reply_unknown_connection_type(rj45):
    rj45.state['connection_type'] = None
    assert rj45._read_reply() is None


def test_read_until_prompt_socket_across_chunks(rj45):
    rj45.socket.recv.side_effect = _socket_replies("Bla", "de A\r\nline 2\n\nc", ">\n", "junk\n")
    assert rj45._read_reply() == ["Blade A", "line 2"]
    rj45.socket.settimeout.assert_called_with(1.0)


def test_read_until_prompt_socket_eof_without_prompt(rj45):
    rj45.socket.recv.side_effect = _socket_replies("1 open\n", "")
    assert rj45._read_reply() == ["1 open"]


def test_read_until_prompt_socket_timeout(rj45):
    rj45.socket.recv.side_effect = socket.timeout("timed out")
    assert rj45._read_reply() is None
    assert "connection lost" in rj45.status_string


def test_read_until_prompt_usb(usb):
    usb.dev.readline.side_effect = [b"1 open\r\n", b"\r\n", b"extra\n", b"c>\r\n", b"never"]
    assert usb._read_reply() == ["1 open", "extra"]
    assert usb.dev.timeout == 1.0


def test_read_until_prompt_usb_timeout_returns_partial(usb):
    usb.dev.readline.side_effect = [b"1 open\n", b""]
    assert usb._read_reply() == ["1 open"]


def test_read_until_prompt_usb_error(usb):
    usb.dev.readline.side_effect = serial.SerialException("unplugged")
    assert usb._read_reply() is None
    assert "USB Read failed" in usb.status_string


# --------------------------------------------------------------------------
# Parsers
# --------------------------------------------------------------------------

@pytest.mark.parametrize("lines, expected", [
    (["1"], 1),
    (["0 closed"], 0),
    (["1 open", "other"], 1),
    ([], None),
    (None, None),
    (["open"], None),
])
def test_parse_ss(ctrl, lines, expected):
    assert ctrl._parse_ss(lines) == expected


def test_parse_ss_blank_line_raises(ctrl):
    # A whitespace-only first line gives IndexError, which _parse_ss does not
    # catch; is_open() then reports the error instead.
    with pytest.raises(IndexError):
        ctrl._parse_ss(["   "])


def test_parse_sv(ctrl):
    lines = ["Blade A", "Enabled ON", "Fault", "Homed ON"]
    assert ctrl._parse_sv(lines) == {
        "blade": "A",
        "flags": {"Enabled": True, "Fault": False, "Homed": True},
    }


def test_parse_sv_empty(ctrl):
    assert ctrl._parse_sv([]) == {"blade": None, "flags": {}}


# --------------------------------------------------------------------------
# is_open / open_shutter / close_shutter
# --------------------------------------------------------------------------

@pytest.mark.parametrize("method", ["is_open", "open_shutter", "close_shutter", "get_status"])
def test_public_methods_require_connection(ctrl, method):
    assert not getattr(ctrl, method)()
    assert ctrl.status_string == "Error: Shutter is not connected"


@pytest.mark.parametrize("reply, expected", [("1\r\nc>\r\n", True), ("0\r\nc>\r\n", False)])
def test_is_open(rj45, reply, expected):
    rj45.socket.recv.side_effect = _socket_replies(reply)
    assert rj45.is_open() is expected
    rj45.socket.sendall.assert_called_once_with(b"ss\r")
    assert rj45.state['shutter_state'] == int(expected)


def test_is_open_unparseable_reply(rj45):
    rj45.socket.recv.side_effect = _socket_replies("garbage\nc>\n")
    assert rj45.is_open() is None
    assert rj45.state['error_code'] == "Failed to get shutter state"


def test_open_shutter_rj45(rj45):
    rj45.socket.recv.side_effect = _socket_replies("c>\n", "1\nc>\n")
    assert rj45.open_shutter() is True
    assert rj45.socket.sendall.call_args_list == [mock.call(b"os\r"), mock.call(b"ss\r")]
    assert rj45.state['is_open'] is True
    assert rj45.state['error_code'] == ''


def test_open_shutter_usb(usb):
    usb.dev.readline.side_effect = [b"c>\n", b"1\n", b"c>\n"]
    assert usb.open_shutter() is True
    assert usb.dev.write.call_args_list == [mock.call(b"os\r"), mock.call(b"ss\r")]
    assert usb.state['is_open'] is True


def test_open_shutter_stays_closed(rj45):
    rj45.socket.recv.side_effect = _socket_replies("c>\n", "0\nc>\n")
    assert rj45.open_shutter() is False
    assert rj45.state['is_open'] is False
    assert rj45.state['error_code'] == "Shutter failed to open"


def test_open_shutter_send_fails(rj45):
    rj45.socket.sendall.side_effect = OSError("broken pipe")
    assert rj45.open_shutter() is False
    assert rj45.state['error_code'] == "Failed to send open command"


def test_close_shutter(rj45):
    rj45.state['is_open'] = True
    rj45.socket.recv.side_effect = _socket_replies("c>\n", "0\nc>\n")
    assert rj45.close_shutter() is True
    assert rj45.socket.sendall.call_args_list == [mock.call(b"cs\r"), mock.call(b"ss\r")]
    assert rj45.state['is_open'] is False
    assert rj45.state['error_code'] == ''


def test_close_shutter_stays_open(rj45):
    rj45.socket.recv.side_effect = _socket_replies("c>\n", "1\nc>\n")
    assert rj45.close_shutter() is False
    assert rj45.state['error_code'] == "Shutter failed to close"


def test_close_shutter_send_fails(rj45):
    rj45.socket.sendall.side_effect = OSError("broken pipe")
    assert rj45.close_shutter() is False
    assert rj45.state['error_code'] == "Failed to send close command"


@pytest.mark.xfail(strict=True,
                   reason="is_open() returns None on error, which close_shutter() "
                          "treats as 'closed' and reports success")
def test_close_shutter_fails_when_state_unknown(rj45):
    rj45.socket.recv.side_effect = _socket_replies("c>\n", "garbage\nc>\n")
    assert rj45.close_shutter() is False


# --------------------------------------------------------------------------
# get_status
# --------------------------------------------------------------------------

def test_get_status(rj45):
    rj45.socket.recv.side_effect = _socket_replies(
        "Blade A\nEnabled ON\nc>\n",
        "Blade B\nFault\nc>\n",
        "System OK\nc>\n",
    )
    status = rj45.get_status()
    assert rj45.socket.sendall.call_args_list == [
        mock.call(b"sv 1\r"), mock.call(b"sv 2\r"), mock.call(b"sv 0\r"),
    ]
    assert status == {
        "0": ["System OK"],
        "Blade_A": {"blade": "A", "flags": {"Enabled": True}},
        "Blade_B": {"blade": "B", "flags": {"Fault": False}},
    }
    assert rj45.status is status


def test_get_status_send_fails(rj45):
    rj45.socket.sendall.side_effect = OSError("broken pipe")
    assert rj45.get_status() == {}


def test_get_status_read_fails(rj45):
    # _read_reply returns None on a socket error, and _parse_sv(None) raises.
    rj45.socket.recv.side_effect = socket.timeout("timed out")
    assert rj45.get_status() == {}
