"""Enable the outbound guard only in explicitly isolated test processes."""
import os

if os.environ.get('MEMO_TEST_NETWORK_GUARD') == '1':
    from network_guard import install
    guard = install()
