#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#

from deluge.core.torrent import Torrent


class MockRPCServer:
    def __init__(self, session_id='session-1'):
        self.session_id = session_id

    def get_session_id(self):
        return self.session_id


def build_torrent(status):
    torrent = Torrent.__new__(Torrent)
    torrent.prev_status = {}
    torrent.rpcserver = MockRPCServer()
    torrent.status_funcs = {
        key: (lambda value=value: value) for key, value in status.items()
    }
    return torrent


def test_get_status_returns_full_payload_when_requested_keyset_expands():
    torrent = build_torrent(
        {
            'state': 'Seeding',
            'progress': 100,
            'save_path': '/downloads',
        }
    )

    assert torrent.get_status(['state', 'progress'], diff=True) == {
        'state': 'Seeding',
        'progress': 100,
    }

    assert torrent.get_status(['state', 'progress', 'save_path'], diff=True) == {
        'state': 'Seeding',
        'progress': 100,
        'save_path': '/downloads',
    }


def test_get_status_does_not_shrink_diff_baseline_after_narrower_request():
    torrent = build_torrent(
        {
            'state': 'Seeding',
            'progress': 100,
            'save_path': '/downloads',
        }
    )
    expected_status = {
        'state': 'Seeding',
        'progress': 100,
        'save_path': '/downloads',
    }

    assert (
        torrent.get_status(['state', 'progress', 'save_path'], diff=True)
        == expected_status
    )
    assert torrent.get_status(['state', 'progress'], diff=True) == {}
    assert torrent.get_status(['state', 'progress', 'save_path'], diff=True) == {}
    assert torrent.prev_status['session-1'] == expected_status


def test_get_status_returns_only_changed_keys_when_keyset_unchanged():
    status = {
        'state': 'Downloading',
        'progress': 50,
        'save_path': '/downloads',
    }
    torrent = Torrent.__new__(Torrent)
    torrent.prev_status = {}
    torrent.rpcserver = MockRPCServer()
    torrent.status_funcs = {key: (lambda k=key: status[k]) for key in status}

    keys = ['state', 'progress', 'save_path']
    assert torrent.get_status(keys, diff=True) == status

    status['progress'] = 100
    assert torrent.get_status(keys, diff=True) == {'progress': 100}
    assert torrent.get_status(keys, diff=True) == {}


def test_get_status_empty_keys_for_plugin_only_poll_preserves_baseline():
    torrent = build_torrent(
        {
            'state': 'Seeding',
            'progress': 100,
        }
    )

    assert torrent.get_status(['state', 'progress'], diff=True) == {
        'state': 'Seeding',
        'progress': 100,
    }
    # When a caller requests only plugin keys (e.g. ['label']), Core.separate_keys
    # passes torrent_keys=[] and all_keys=False into Torrent.get_status.
    assert torrent.get_status([], diff=True, all_keys=False) == {}
    assert torrent.get_status(['state', 'progress'], diff=True) == {}


def test_get_status_isolates_baselines_per_session_id():
    torrent = build_torrent(
        {
            'state': 'Seeding',
            'progress': 100,
            'save_path': '/downloads',
        }
    )

    torrent.rpcserver.session_id = 'session-1'
    assert torrent.get_status(['state', 'progress', 'save_path'], diff=True) == {
        'state': 'Seeding',
        'progress': 100,
        'save_path': '/downloads',
    }

    torrent.rpcserver.session_id = 'session-2'
    assert torrent.get_status(['state'], diff=True) == {'state': 'Seeding'}

    torrent.rpcserver.session_id = 'session-1'
    assert torrent.get_status(['state', 'progress', 'save_path'], diff=True) == {}


def test_get_status_diff_false_does_not_overwrite_diff_baseline():
    status = {'state': 'Downloading', 'progress': 25}
    torrent = Torrent.__new__(Torrent)
    torrent.prev_status = {}
    torrent.rpcserver = MockRPCServer()
    torrent.status_funcs = {key: (lambda k=key: status[k]) for key in status}

    assert torrent.get_status(['state', 'progress'], diff=True) == status
    status['progress'] = 75
    assert torrent.get_status(['state'], diff=False) == {'state': 'Downloading'}
    assert torrent.get_status(['state', 'progress'], diff=True) == {'progress': 75}


def test_get_status_disjoint_keyset_round_trip_keeps_baseline():
    torrent = build_torrent(
        {
            'state': 'Seeding',
            'progress': 100,
            'save_path': '/downloads',
            'label': 'linux',
        }
    )

    assert torrent.get_status(['state', 'progress'], diff=True) == {
        'state': 'Seeding',
        'progress': 100,
    }
    assert torrent.get_status(['save_path', 'label'], diff=True) == {
        'save_path': '/downloads',
        'label': 'linux',
    }
    assert torrent.get_status(['state', 'progress'], diff=True) == {}


def test_get_status_first_diff_result_does_not_alias_baseline():
    torrent = build_torrent({'state': 'Seeding', 'progress': 100})

    result = torrent.get_status(['state', 'progress'], diff=True)
    result['progress'] = 0

    assert torrent.get_status(['state', 'progress'], diff=True) == {}
