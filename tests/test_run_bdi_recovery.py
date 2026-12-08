import contextlib
import email
from email.message import EmailMessage
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import run_bdi


class RecoveryTests(unittest.TestCase):
    def test_repeated_download_reuses_identical_file_but_keeps_changed_report(self):
        def message(payload):
            msg = EmailMessage()
            msg.set_content('report')
            msg.add_attachment(payload, maintype='application', subtype='pdf',
                               filename='Baltic Capesize Index.pdf')
            return msg.as_bytes()

        mailbox = Mock()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            mailbox.fetch.return_value = ('OK', [(b'', message(b'first report'))])
            first = run_bdi.download_attachments(mailbox, b'1', folder)
            second = run_bdi.download_attachments(mailbox, b'1', folder)
            self.assertEqual(first, second)
            self.assertEqual(len(list(folder.iterdir())), 1)
            mailbox.fetch.return_value = ('OK', [(b'', message(b'updated report'))])
            changed = run_bdi.download_attachments(mailbox, b'1', folder)
            self.assertNotEqual(first, changed)
            self.assertEqual(first[0].read_bytes(), b'first report')
            self.assertEqual(changed[0].read_bytes(), b'updated report')

    def test_parse_only_recovers_without_mailbox_or_network(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            attachments = root / 'attachments'
            day = attachments / '2026-12-07'
            day.mkdir(parents=True)
            (day / 'Baltic Capesize Index.pdf').touch()
            parsed = {'date': '2026-12-07', 'BDI': 3295, 'BCI': 5256}
            with patch.object(run_bdi, 'ATTACH_DIR', attachments), \
                 patch.object(run_bdi, 'JSON_DIR', root / 'json'), \
                 patch.object(run_bdi, 'CSV_PATH', root / 'history.csv'), \
                 patch.object(run_bdi, 'login') as login, \
                 patch('parse_bdi.parse_day', return_value=parsed), \
                 patch('fast_baltic_indices.fetch_fast_baltic_indices') as fast, \
                 patch('sys.argv', ['run_bdi.py', '--date', '2026-12-07',
                                    '--parse-only', '--no-fast-indices']), \
                 contextlib.redirect_stdout(io.StringIO()):
                run_bdi.main()
            login.assert_not_called()
            fast.assert_not_called()
            self.assertTrue((root / 'json' / 'bdi_2026-12-07.json').exists())
            self.assertIn('3295', (root / 'history.csv').read_text())
