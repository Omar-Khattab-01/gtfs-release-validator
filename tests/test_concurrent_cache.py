import gc
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from gtfs_validator import cache_store, feed_index
from test_validator import write_feed


class ConcurrentCacheTests(unittest.TestCase):
    def test_simultaneous_fingerprints_preserve_every_source_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            for number in range(4):write_feed(root/f'feed-{number}.zip')
            # All processes read the old manifest before hashing; this lost
            # three records before publication was protected by an OS lock.
            script='''
import sys,time
from pathlib import Path
from gtfs_validator import source_cache
root=Path(sys.argv[1]);number=sys.argv[2];original=source_cache._hash_source
def synchronized_hash(path):
    (root/('ready-'+number)).touch();deadline=time.monotonic()+15
    while len(list(root.glob('ready-*')))<4:
        if time.monotonic()>deadline:raise TimeoutError('Fingerprint barrier')
        time.sleep(.01)
    return original(path)
source_cache._hash_source=synchronized_hash
source_cache.fingerprint(root/('feed-'+number+'.zip'))
'''
            env={**os.environ,'GTFS_VALIDATOR_CACHE_DIR':str(root/'cache')}
            workers=[]
            try:
                for number in range(4):
                    workers.append(subprocess.Popen([sys.executable,'-c',script,str(root),str(number)],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True))
                for worker in workers:
                    out,err=worker.communicate(timeout=20)
                    self.assertEqual(0,worker.returncode,out+err)
                manifest=json.loads((root/'cache/source-paths.json').read_text())
                self.assertEqual({str((root/f'feed-{number}.zip').resolve()) for number in range(4)}, {row['path'] for row in manifest['sources'].values()})
            finally:
                for worker in workers:
                    if worker.poll() is None:worker.kill();worker.wait()

    def test_saved_index_snapshot_survives_offload_with_or_without_hard_links(self):
        for hard_links in (True,False):
            with self.subTest(hard_links=hard_links), tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{'GTFS_VALIDATOR_CACHE_DIR':directory}):
                path=Path(directory)/'feed.zip';write_feed(path)
                first=feed_index.get_index(str(path),persist=True);saved=first.saved_database
                feed_index.clear_indexes();del first;gc.collect()
                with patch('gtfs_validator.feed_index.os.link',side_effect=OSError('Hard links unavailable')) if not hard_links else patch('gtfs_validator.feed_index._snapshot',wraps=feed_index._snapshot):
                    reader=feed_index.get_index(str(path))
                self.assertEqual('Reused saved index',reader.cache_status)
                self.assertNotEqual(reader.database,saved)
                saved.unlink()
                self.assertEqual(['1','2'],[row['stop_sequence'] for row in reader.lookup('stop_times.txt','t1')])
                # Saving again republishes the intact private index, without
                # parsing the original archive a second time.
                with patch('zipfile.ZipFile',side_effect=AssertionError('ZIP reparsed')):
                    feed_index.get_index(str(path),persist=True)
                self.assertTrue(saved.is_file())
                feed_index.clear_indexes();del reader;gc.collect()

    def test_windows_metadata_lock_uses_and_releases_the_same_byte(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);msvcrt=Mock(LK_NBLCK=2,LK_UNLCK=0)
            with patch('gtfs_validator.cache_store.cache_root',return_value=root), \
                 patch('gtfs_validator.cache_store.os.name','nt'),patch.dict(sys.modules,{'msvcrt':msvcrt}):
                with self.assertRaisesRegex(RuntimeError,'test failure'):
                    with cache_store.metadata_lock():raise RuntimeError('test failure')
            calls=msvcrt.locking.call_args_list
            self.assertEqual(2,len(calls));self.assertEqual(calls[0].args[0],calls[1].args[0])
            self.assertEqual((2,1),calls[0].args[1:]);self.assertEqual((0,1),calls[1].args[1:])
