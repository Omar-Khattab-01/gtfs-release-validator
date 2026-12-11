import errno
import io
import socket
import unittest
from contextlib import redirect_stdout
from http.server import ThreadingHTTPServer
from unittest.mock import Mock, patch

from gtfs_validator import __version__
from gtfs_validator.web import ValidatorHandler, ValidatorServer, serve


class StartupTests(unittest.TestCase):
    def test_browser_launch_uses_free_port_when_old_copy_is_running(self):
        with ThreadingHTTPServer(('127.0.0.1', 0), ValidatorHandler) as old:
            ports = []
            output = io.StringIO()
            with patch.object(ThreadingHTTPServer, 'serve_forever',
                              lambda server: ports.append(server.server_port)), \
                    patch('gtfs_validator.web.threading.Timer') as timer, \
                    redirect_stdout(output):
                serve(port=old.server_port, open_browser=True)
            self.assertNotEqual(old.server_port, ports[0])
            self.assertIn(f'http://127.0.0.1:{ports[0]}', timer.call_args.kwargs['args'])
            self.assertIn(f'GTFS Validator {__version__}', output.getvalue())
            self.assertIn('Application folder:', output.getvalue())
            self.assertEqual(old.server_port, old.socket.getsockname()[1])

    def test_explicit_server_port_without_browser_stays_strict(self):
        with ThreadingHTTPServer(('127.0.0.1', 0), ValidatorHandler) as old:
            with self.assertRaises(OSError):
                serve(port=old.server_port)

    def test_permission_errors_are_not_treated_as_busy_ports(self):
        with patch('gtfs_validator.web.ValidatorServer',
                   side_effect=PermissionError(errno.EACCES, 'Permission denied')) as factory:
            with self.assertRaises(PermissionError):
                serve(open_browser=True)
            self.assertEqual(1, factory.call_count)

    def test_windows_binding_is_exclusive_and_disables_address_reuse(self):
        server=ValidatorServer.__new__(ValidatorServer);server.socket=Mock()
        with patch('gtfs_validator.web.sys.platform','win32'), \
             patch.object(socket,'SO_EXCLUSIVEADDRUSE',-5,create=True), \
             patch.object(ThreadingHTTPServer,'server_bind') as bind:
            server.server_bind()
        server.socket.setsockopt.assert_called_once_with(socket.SOL_SOCKET,-5,1)
        self.assertFalse(server.allow_reuse_address);bind.assert_called_once()

    def test_port_sharing_is_disabled_even_when_python_httpserver_enables_it(self):
        with patch.object(ThreadingHTTPServer,'allow_reuse_port',True,create=True):
            with ValidatorServer(('127.0.0.1',0),ValidatorHandler) as first:
                with self.assertRaises(OSError):ValidatorServer(first.server_address,ValidatorHandler)
            self.assertFalse(ValidatorServer.allow_reuse_port)

    def test_windows_exclusive_bind_conflict_uses_an_independent_port(self):
        conflict=PermissionError(errno.EACCES,'Exclusive address in use');conflict.winerror=10013
        server=Mock(server_port=54321)
        with patch('gtfs_validator.web.sys.platform','win32'), \
             patch('gtfs_validator.web.ValidatorServer',side_effect=[conflict,server]) as factory, \
             patch('gtfs_validator.web.threading.Timer') as timer,redirect_stdout(io.StringIO()):
            serve(port=8765,open_browser=True)
        self.assertEqual([(('127.0.0.1',8765),ValidatorHandler),(('127.0.0.1',0),ValidatorHandler)], [call.args for call in factory.call_args_list])
        self.assertEqual(('http://127.0.0.1:54321',),timer.call_args.kwargs['args'])

    def test_launcher_uses_unbuffered_logs_and_opens_the_bound_instance(self):
        from pathlib import Path
        launch=(Path(__file__).resolve().parents[1]/'start_windows.bat').read_text()
        self.assertIn('py -3 -u -m gtfs_validator serve --open',launch)

    def test_automatic_port_opens_the_actual_bound_address(self):
        ports = []
        with patch.object(ThreadingHTTPServer, 'serve_forever',
                          lambda server: ports.append(server.server_port)), \
                patch('gtfs_validator.web.threading.Timer') as timer, \
                redirect_stdout(io.StringIO()):
            serve(port=0, open_browser=True)
        self.assertGreater(ports[0], 0)
        self.assertEqual((f'http://127.0.0.1:{ports[0]}',), timer.call_args.kwargs['args'])


if __name__ == '__main__':
    unittest.main()
