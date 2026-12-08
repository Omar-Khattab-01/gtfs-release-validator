import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from gtfs_validator import java_runtime, setup_mobilitydata
from gtfs_validator.final_checks import mobility_checks


class JavaRuntimeTests(unittest.TestCase):
    def setUp(self):
        java_runtime._probe_version.cache_clear()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name).resolve()
        self.settings = self.root/'settings.json'
        self.environment = patch.dict(os.environ, {'GTFS_VALIDATOR_SETTINGS_FILE':str(self.settings)}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.addCleanup(java_runtime._probe_version.cache_clear)

    def binary(self, name='runtime/java.exe'):
        path = self.root/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.touch()
        return path

    def test_old_java_on_path_is_not_used_for_canonical_and_setup_does_not_download(self):
        binary = self.binary()
        with patch('gtfs_validator.java_runtime.shutil.which',return_value=str(binary)), \
             patch('gtfs_validator.java_runtime.subprocess.run',return_value=subprocess.CompletedProcess([],0,stdout='java version "1.8.0_401"')) as process, \
             patch('gtfs_validator.setup_mobilitydata.urllib.request.urlopen') as download:
            result, folder = mobility_checks('unused.zip','2026-12-08')
            self.assertEqual('unavailable',result['status'])
            self.assertIn('Java 8',result['message'])
            self.assertIn(str(binary),result['message'])
            self.assertIn('configure_java.bat',result['message'])
            self.assertIsNone(folder)
            with self.assertRaises(SystemExit) as exit_error:
                setup_mobilitydata.main()
            self.assertEqual(1,exit_error.exception.code)
            download.assert_not_called()
            # A version check is cached across the feeds and setup; no GTFS JAR ran.
            self.assertEqual(1,process.call_count)
            self.assertEqual([str(binary),'-version'],process.call_args.args[0])

    def test_legacy_usage_output_does_not_count_as_a_working_runtime(self):
        binary = self.binary()
        usage = '-Xmx2g: illegal argument usage: java [-options] class -ms -mx Java heap size'
        with patch('gtfs_validator.java_runtime.shutil.which',return_value=str(binary)), \
             patch('gtfs_validator.java_runtime.subprocess.run',return_value=subprocess.CompletedProcess([],0,stdout=usage)):
            with self.assertRaisesRegex(ValueError,'unrecognized Java runtime'):
                java_runtime.find_java()

    def test_java_home_takes_precedence_over_an_old_system_java(self):
        binary = self.binary('Java 21/bin/'+('java.exe' if os.name=='nt' else 'java'))
        old = self.binary('system/java.exe')
        with patch.dict(os.environ, {'JAVA_HOME':str(binary.parent.parent)}), \
             patch('gtfs_validator.java_runtime.shutil.which',return_value=str(old)), \
             patch('gtfs_validator.java_runtime.subprocess.run',return_value=subprocess.CompletedProcess([],0,stdout='openjdk version "21.0.10"')) as process:
            self.assertEqual(str(binary),java_runtime.find_java())
            self.assertEqual(str(binary),process.call_args.args[0][0])
            self.assertEqual(1,process.call_count)

    def test_saved_eclipse_runtime_is_verified_and_ignores_path(self):
        root = self.root/'Eclipse with spaces'
        binary = self.binary('Eclipse with spaces/plugins/org.eclipse.justj.openjdk.hotspot.jre.full.win32.x86_64_21/jre/bin/java.exe')
        eclipse = root/'eclipse.exe'
        eclipse.touch()
        (root/'eclipse.ini').write_text('-vm\n'+str(binary.parent.relative_to(root))+'\n-vmargs\n',encoding='utf-8')
        with patch('gtfs_validator.java_runtime.subprocess.run',return_value=subprocess.CompletedProcess([],0,stdout='openjdk version "21.0.10"')) as process, \
             patch('gtfs_validator.java_runtime.shutil.which',side_effect=AssertionError('Saved Java must take precedence')):
            chosen, _ = java_runtime.save_java('"'+str(eclipse)+'"')
            self.assertEqual(binary,chosen)
            for _ in range(5):
                self.assertEqual(str(binary),java_runtime.find_java())
            self.assertEqual(1,process.call_count)

    def test_a_replaced_saved_runtime_is_checked_again(self):
        binary = self.binary()
        self.settings.write_text(json.dumps({'java_executable':str(binary)}))
        with patch('gtfs_validator.java_runtime.subprocess.run',return_value=subprocess.CompletedProcess([],0,stdout='openjdk version "21.0.10"')):
            self.assertEqual(str(binary),java_runtime.find_java())
        binary.write_bytes(b'replaced by a different runtime')
        with patch('gtfs_validator.java_runtime.subprocess.run',return_value=subprocess.CompletedProcess([],0,stdout='java version "1.8.0"')):
            with self.assertRaisesRegex(ValueError,'Java 8'):
                java_runtime.find_java()

    def test_new_version_format_and_environment_option_changes_are_supported(self):
        binary = self.binary()
        output='Picked up JAVA_TOOL_OPTIONS: -Dexample=1.2\nopenjdk 21.0.10 2026-01-20\nOpenJDK Runtime Environment'
        with patch('gtfs_validator.java_runtime.subprocess.run',return_value=subprocess.CompletedProcess([],0,stdout=output)) as process:
            self.assertEqual(binary,java_runtime.validate_java(binary)[0])
            with patch.dict(os.environ,{'JAVA_TOOL_OPTIONS':'-Dexample=1.2'}):
                self.assertEqual(binary,java_runtime.validate_java(binary)[0])
            self.assertEqual(2,process.call_count)

    def test_a_blocked_or_nonresponsive_executable_has_actionable_errors(self):
        binary = self.binary()
        for error in (PermissionError('Blocked by device policy'),subprocess.TimeoutExpired([str(binary)],20)):
            with self.subTest(error=error), patch('gtfs_validator.java_runtime.subprocess.run',side_effect=error):
                with self.assertRaisesRegex(ValueError,'configure_java.bat'):
                    java_runtime.validate_java(binary)


if __name__ == '__main__':
    unittest.main()
