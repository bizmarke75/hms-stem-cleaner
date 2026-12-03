import threading
import unittest

from hms_stem_cleaner_app import _vst3_host_thread


class VST3HostThreadTests(unittest.TestCase):
    def test_calls_from_separate_workers_share_one_host_thread(self):
        @_vst3_host_thread
        def host_thread_id():
            return threading.get_ident()

        caller_ids = []
        host_ids = []

        def invoke():
            caller_ids.append(threading.get_ident())
            host_ids.append(host_thread_id())

        workers = [threading.Thread(target=invoke) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()

        self.assertEqual(len(set(caller_ids)), 2)
        self.assertEqual(len(set(host_ids)), 1)
        self.assertNotIn(host_ids[0], caller_ids)


if __name__ == "__main__":
    unittest.main()
