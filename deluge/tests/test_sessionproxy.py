#
# Copyright (C) 2016 bendikro <bro.devel+deluge@gmail.com>
#
# This file is part of Deluge and is licensed under GNU General Public License 3.0, or later, with
# the additional special exception to link portions of this program with the OpenSSL library.
# See LICENSE for more details.
#
import pytest
from twisted.internet.defer import fail, maybeDeferred, succeed
from twisted.internet.task import Clock

import deluge.component as component
import deluge.ui.sessionproxy
from deluge.conftest import BaseTestCase
from deluge.core.torrent import Torrent
from deluge.tests.test_torrent_status_diff import MockRPCServer


class Core:
    def __init__(self):
        self.reset()

    def reset(self):
        self.torrents = {}
        self.torrents['a'] = {'key1': 1, 'key2': 2, 'key3': 3}
        self.torrents['b'] = {'key1': 1, 'key2': 2, 'key3': 3}
        self.torrents['c'] = {'key1': 1, 'key2': 2, 'key3': 3}
        self.current_session = 'sessionproxy'
        self.prev_status = {}
        self.calls = []
        self.fail_diff = set()

    def _get_requested_status(self, torrent_id, keys):
        if not keys:
            keys = list(self.torrents[torrent_id])
        # Like the daemon, silently drop keys it does not know.
        status = self.torrents[torrent_id]
        return {key: status[key] for key in keys if key in status}

    def _get_torrent_ids(self, filter_dict):
        if not filter_dict:
            return list(self.torrents)

        if 'id' in filter_dict:
            return list(filter_dict['id'])

        torrent_ids = []
        for torrent_id, torrent in self.torrents.items():
            if all(
                (torrent_id if field == 'hash' else torrent.get(field)) in values
                for field, values in filter_dict.items()
            ):
                torrent_ids.append(torrent_id)
        return torrent_ids

    def _get_diff_status(self, torrent_id, current_status):
        prev_status = self.prev_status.setdefault(self.current_session, {}).get(
            torrent_id
        )
        if prev_status is None:
            status = dict(current_status)
            self.prev_status[self.current_session][torrent_id] = dict(current_status)
        elif any(key not in prev_status for key in current_status):
            prev_status.update(current_status)
            status = dict(current_status)
        else:
            status = {}
            for key, value in current_status.items():
                if prev_status[key] != value:
                    status[key] = value
            prev_status.update(current_status)
        return status

    def get_session_state(self):
        return maybeDeferred(self.torrents.keys)

    def get_torrent_status(self, torrent_id, keys, diff=False):
        self.calls.append((list(keys), diff))
        if diff in self.fail_diff:
            return fail(RuntimeError(f'get_torrent_status diff={diff} failed'))
        current_status = self._get_requested_status(torrent_id, keys)
        if not diff:
            return succeed(current_status)

        return succeed(self._get_diff_status(torrent_id, current_status))

    def get_torrents_status(self, filter_dict, keys, diff=False):
        self.calls.append((list(keys), diff))
        if diff in self.fail_diff:
            return fail(RuntimeError(f'get_torrents_status diff={diff} failed'))
        torrents = self._get_torrent_ids(filter_dict)
        ret = {}
        for torrent_id in torrents:
            current_status = self._get_requested_status(torrent_id, keys)
            if diff:
                ret[torrent_id] = self._get_diff_status(torrent_id, current_status)
            else:
                ret[torrent_id] = current_status
        return succeed(ret)


class TorrentCore:
    """Serves status from real Torrent.get_status, as TorrentManager does."""

    def __init__(self, statuses):
        self.torrents = {}
        for torrent_id, status in statuses.items():
            torrent = Torrent.__new__(Torrent)
            torrent.prev_status = {}
            torrent.rpcserver = MockRPCServer()
            torrent.status_funcs = {
                key: (lambda status=status, k=key: status[k]) for key in status
            }
            self.torrents[torrent_id] = torrent

    def _get_status(self, torrent_id, keys, diff):
        torrent = self.torrents[torrent_id]
        torrent_keys = [key for key in keys if key in torrent.status_funcs]
        return torrent.get_status(torrent_keys, diff, all_keys=not keys)

    def get_torrent_status(self, torrent_id, keys, diff=False):
        return succeed(self._get_status(torrent_id, keys, diff))

    def get_torrents_status(self, filter_dict, keys, diff=False):
        return succeed(
            {
                torrent_id: self._get_status(torrent_id, keys, diff)
                for torrent_id in filter_dict['id']
            }
        )


class Client:
    def __init__(self):
        self.core = Core()

    def __noop__(self, *args, **kwargs):
        return None

    def __getattr__(self, *args, **kwargs):
        return self.__noop__


client = Client()


class TestSessionProxy(BaseTestCase):
    def set_up(self):
        self.clock = Clock()
        self.patch(deluge.ui.sessionproxy, 'time', self.clock.seconds)
        self.patch(deluge.ui.sessionproxy, 'client', client)
        self.sp = deluge.ui.sessionproxy.SessionProxy()
        client.core.reset()
        d = self.sp.start()

        def do_get_torrents_status(torrent_ids):
            inital_keys = []
            # Advance clock to expire the cache times
            self.clock.advance(2)
            return self.sp.get_torrents_status({'id': torrent_ids}, inital_keys)

        d.addCallback(do_get_torrents_status)
        return d

    def tear_down(self):
        return component.deregister(self.sp)

    def test_startup(self):
        assert client.core.torrents['a'] == self.sp.torrents['a'][1]

    async def test_get_torrent_status_no_change(self):
        result = await self.sp.get_torrent_status('a', [])
        assert result == client.core.torrents['a']

    async def test_get_torrent_status_change_with_cache(self):
        client.core.torrents['a']['key1'] = 2
        result = await self.sp.get_torrent_status('a', ['key1'])
        assert result == {'key1': 1}

    async def test_get_torrent_status_change_without_cache(self):
        client.core.torrents['a']['key1'] = 2
        self.clock.advance(self.sp.cache_time + 0.1)
        result = await self.sp.get_torrent_status('a', [])
        assert result == client.core.torrents['a']

    async def test_get_torrent_status_key_not_updated(self):
        self.clock.advance(self.sp.cache_time + 0.1)
        self.sp.get_torrent_status('a', ['key1'])
        client.core.torrents['a']['key2'] = 99
        result = await self.sp.get_torrent_status('a', ['key2'])
        assert result == {'key2': 99}

    async def test_get_torrents_status_key_not_updated(self):
        self.clock.advance(self.sp.cache_time + 0.1)
        self.sp.get_torrents_status({'id': ['a']}, ['key1'])
        client.core.torrents['a']['key2'] = 99
        result = await self.sp.get_torrents_status({'id': ['a']}, ['key2'])
        assert result == {'a': {'key2': 99}}

    async def test_get_torrent_status_fetches_full_when_cache_missing_keys(self):
        client.core.torrents['a'] = {
            'hash': 'a',
            'state': 'Seeding',
            'progress': 100,
            'save_path': '/downloads',
            'label': 'linux',
        }
        expected_status = {
            'state': 'Seeding',
            'progress': 100,
            'save_path': '/downloads',
            'label': 'linux',
        }
        client.core.prev_status = {}
        self.sp.torrents['a'] = [self.clock.seconds() - self.sp.cache_time - 1, {}]
        self.sp.cache_times['a'] = {}

        result = await client.core.get_torrent_status(
            'a', ['state', 'progress', 'save_path', 'label'], True
        )
        assert result == expected_status

        result = await self.sp.get_torrent_status(
            'a', ['state', 'progress', 'save_path', 'label']
        )
        assert result == expected_status

    async def test_get_torrents_status_fetches_full_when_filtered_cache_missing_keys(
        self,
    ):
        client.core.torrents['a'] = {
            'hash': 'a',
            'state': 'Seeding',
            'progress': 100,
            'save_path': '/downloads',
            'label': 'linux',
        }
        expected_status = {
            'state': 'Seeding',
            'progress': 100,
            'save_path': '/downloads',
            'label': 'linux',
        }
        client.core.prev_status = {}
        self.sp.torrents['a'] = [self.clock.seconds() - self.sp.cache_time - 1, {}]
        self.sp.cache_times['a'] = {}

        result = await client.core.get_torrents_status(
            {'id': ['a']}, ['state', 'progress', 'save_path', 'label'], True
        )
        assert result == {'a': expected_status}

        result = await self.sp.get_torrents_status(
            {'hash': 'a'}, ['state', 'progress', 'save_path', 'label']
        )
        assert result == {'a': expected_status}

    async def test_get_torrents_status_mixed_full_diff_and_cached(self):
        now = self.clock.seconds()
        expired = now - self.sp.cache_time - 1
        # 'a' lacks 'key2'; the seeded daemon baseline omits it from the diff,
        # so it must come from the diff=False follow-up.
        self.sp.torrents['a'] = [expired, {'key1': 1}]
        self.sp.cache_times['a'] = {'key1': expired}
        # 'b' has both keys but expired, and 'key2' changed on core -> diff returns it
        self.sp.torrents['b'] = [expired, {'key1': 1, 'key2': 2}]
        self.sp.cache_times['b'] = {'key1': expired, 'key2': expired}
        client.core.torrents['b']['key2'] = 20
        # 'c' has both keys fresh in cache -> served from cache even if core changed
        self.sp.torrents['c'] = [now, {'key1': 1, 'key2': 2}]
        self.sp.cache_times['c'] = {'key1': now, 'key2': now}
        client.core.torrents['c']['key2'] = 30

        result = await self.sp.get_torrents_status(
            {'id': ['a', 'b', 'c']}, ['key1', 'key2']
        )
        assert result == {
            'a': {'key1': 1, 'key2': 2},
            'b': {'key1': 1, 'key2': 20},
            'c': {'key1': 1, 'key2': 2},
        }

    async def test_empty_keys_with_empty_cache_fetches_full_status(self):
        expired = self.clock.seconds() - self.sp.cache_time - 1
        # Seed core diff baseline for all keys on 'a' and 'b'
        await client.core.get_torrents_status({'id': ['a', 'b']}, [], True)
        self.sp.torrents['a'] = [expired, {}]
        self.sp.cache_times['a'] = {}
        self.sp.torrents['b'] = [expired, {}]
        self.sp.cache_times['b'] = {}

        single_result = await self.sp.get_torrent_status('a', [])
        assert single_result == client.core.torrents['a']

        multi_result = await self.sp.get_torrents_status({'id': ['b']}, [])
        assert multi_result == {'b': client.core.torrents['b']}

    def test_on_torrent_state_changed_updates_cached_state(self):
        self.sp.torrents['a'][1]['state'] = 'Paused'

        self.sp.on_torrent_state_changed('a', 'Seeding')

        assert self.sp.torrents['a'][1]['state'] == 'Seeding'

    async def test_get_torrents_status_propagates_rpc_failure(self):
        expired = self.clock.seconds() - self.sp.cache_time - 1
        # 'a' lacks key2 (full fetch); 'b' is complete but expired (diff fetch).
        cases = [({False}, ['a']), ({True}, ['b']), ({False, True}, ['a', 'b'])]
        for fail_diff, torrent_ids in cases:
            self.sp.torrents['a'] = [expired, {'key1': 1}]
            self.sp.cache_times['a'] = {'key1': expired}
            self.sp.torrents['b'] = [expired, {'key1': 1, 'key2': 2}]
            self.sp.cache_times['b'] = {'key1': expired, 'key2': expired}
            client.core.fail_diff = fail_diff

            with pytest.raises(RuntimeError, match='get_torrents_status diff='):
                await self.sp.get_torrents_status({'id': torrent_ids}, ['key1', 'key2'])

    async def test_keyword_filter_skips_untracked_torrent(self):
        client.core.torrents['d'] = {'key1': 1, 'key2': 2, 'key3': 3}
        self.clock.advance(self.sp.cache_time + 0.1)

        result = await self.sp.get_torrents_status({'key1': [1]}, ['key1', 'key2'])

        assert result == {tid: {'key1': 1, 'key2': 2} for tid in ('a', 'b', 'c')}

    async def test_empty_keys_fetches_full_status_when_cache_has_only_state(self):
        expired = self.clock.seconds() - self.sp.cache_time - 1
        for torrent_id in ('a', 'b'):
            client.core.torrents[torrent_id]['state'] = 'Seeding'
            self.sp.torrents[torrent_id] = [expired, {}]
            self.sp.cache_times[torrent_id] = {}
            self.sp.on_torrent_state_changed(torrent_id, 'Seeding')

        single_result = await self.sp.get_torrent_status('a', [])
        assert single_result == client.core.torrents['a']

        multi_result = await self.sp.get_torrents_status({'id': ['b']}, [])
        assert multi_result == {'b': client.core.torrents['b']}

    async def test_refetch_with_missing_key_keeps_diff_baseline_in_sync(self):
        refetches = {
            'a': lambda keys: self.sp.get_torrent_status('a', keys),
            'b': lambda keys: self.sp.get_torrents_status({'id': ['b']}, keys),
        }
        for torrent_id, refetch in refetches.items():
            core_status = client.core.torrents[torrent_id]
            self.clock.advance(self.sp.cache_time + 0.1)
            # Diff poll records key1 = 1 (v0) in the daemon baseline.
            await self.sp.get_torrents_status({'id': [torrent_id]}, ['key1'])

            core_status['key1'] = 5
            core_status['key4'] = 4
            self.clock.advance(self.sp.cache_time + 0.1)
            await refetch(['key1', 'key4'])

            core_status['key1'] = 1
            self.clock.advance(self.sp.cache_time + 0.1)
            result = await self.sp.get_torrents_status({'id': [torrent_id]}, ['key1'])
            assert result == {torrent_id: {'key1': 1}}

    async def test_torrent_added_after_keyword_poll_keeps_diff_baseline_in_sync(self):
        client.core.torrents['d'] = {'key1': 1, 'key2': 2, 'key3': 3}
        # The keyword poll records key2 = 2 for 'd' before its TorrentAddedEvent.
        await self.sp.get_torrents_status({'key1': [1]}, ['key2'])

        client.core.torrents['d']['key2'] = 5
        self.sp.on_torrent_added('d', False)

        client.core.torrents['d']['key2'] = 2
        self.clock.advance(self.sp.cache_time + 0.1)
        result = await self.sp.get_torrents_status({'id': ['d']}, ['key2'])
        assert result == {'d': {'key2': 2}}

    async def test_unknown_key_does_not_force_diff_false_polls(self):
        keys = ['key1', 'public']
        fetches = [
            lambda: self.sp.get_torrent_status('a', keys),
            lambda: self.sp.get_torrents_status({'id': ['b']}, keys),
            lambda: self.sp.get_torrents_status({'key1': [1]}, keys),
        ]
        for fetch in fetches:
            self.clock.advance(self.sp.cache_time + 0.1)
            await fetch()
            for _poll in range(2):
                client.core.calls = []
                self.clock.advance(self.sp.cache_time + 0.1)
                await fetch()
                assert client.core.calls == [(keys, True)]

    async def test_untracked_torrent_is_cached_as_full_list_entry(self):
        client.core.torrents['d'] = {'key1': 1, 'key2': 2, 'key3': 3}
        # Another caller on this session seeds the baseline, so the diff is partial.
        await client.core.get_torrent_status('d', ['key1', 'key2'], True)
        client.core.torrents['d']['key1'] = 5

        result = await self.sp.get_torrent_status('d', ['key1', 'key2'])
        assert result == {'key1': 5, 'key2': 2}

        client.core.torrents['d']['key1'] = 6
        self.clock.advance(self.sp.cache_time + 0.1)
        result = await self.sp.get_torrents_status({'id': ['d']}, ['key1'])
        assert result == {'d': {'key1': 6}}

    async def test_unchanged_keys_stay_fresh_after_diff_poll(self):
        keys = ['key1', 'key2']
        self.clock.advance(self.sp.cache_time + 0.1)
        await self.sp.get_torrents_status({'id': ['a']}, keys)

        client.core.calls = []
        result = await self.sp.get_torrents_status({'id': ['a']}, keys)

        assert result == {'a': {'key1': 1, 'key2': 2}}
        assert client.core.calls == []

    async def test_empty_keys_diff_refreshes_unchanged_cached_keys(self):
        self.clock.advance(self.sp.cache_time + 0.1)
        await self.sp.get_torrent_status('a', [])
        await self.sp.get_torrents_status({'id': ['b']}, [])

        client.core.calls = []
        single_result = await self.sp.get_torrent_status('a', ['key1'])
        multi_result = await self.sp.get_torrents_status({'id': ['b']}, ['key1'])

        assert single_result == {'key1': 1}
        assert multi_result == {'b': {'key1': 1}}
        assert client.core.calls == []

    async def test_empty_keys_poll_skips_follow_up_once_fully_cached(self):
        client.core.torrents['a']['key1'] = 9
        client.core.torrents['b']['key2'] = 8
        client.core.calls = []
        self.clock.advance(self.sp.cache_time + 0.1)

        single_result = await self.sp.get_torrent_status('a', [])
        multi_result = await self.sp.get_torrents_status({'id': ['b']}, [])

        assert single_result == {'key1': 9, 'key2': 2, 'key3': 3}
        assert multi_result == {'b': {'key1': 1, 'key2': 8, 'key3': 3}}
        assert client.core.calls == [([], True), ([], True)]

    async def test_empty_keys_fetch_of_untracked_torrent_skips_follow_up(self):
        client.core.torrents['d'] = {'key1': 1, 'key2': 2, 'key3': 3}
        client.core.calls = []

        result = await self.sp.get_torrent_status('d', [])

        assert result == client.core.torrents['d']
        assert client.core.calls == [([], True)]

    async def test_empty_keys_fetches_full_status_for_fresh_partial_entry(self):
        for torrent_id in ('a', 'b'):
            self.sp.on_torrent_added(torrent_id, False)
        # The keyed fetches refresh each entry's time but cache only key1.
        await self.sp.get_torrent_status('a', ['key1'])
        await self.sp.get_torrents_status({'id': ['b']}, ['key1'])

        single_result = await self.sp.get_torrent_status('a', [])
        multi_result = await self.sp.get_torrents_status({'id': ['b']}, [])

        assert single_result == client.core.torrents['a']
        assert multi_result == {'b': client.core.torrents['b']}

    async def test_partial_diff_merges_into_cache(self):
        keys = ['key1', 'key2', 'key3']
        client.core.torrents['a']['key2'] = 99
        client.core.calls = []
        self.clock.advance(self.sp.cache_time + 0.1)

        result = await self.sp.get_torrents_status({'id': ['a']}, keys)

        assert result == {'a': {'key1': 1, 'key2': 99, 'key3': 3}}
        assert client.core.calls == [(keys, True)]

    async def test_expired_complete_entry_fetches_with_diff(self):
        keys = ['key1', 'key2']
        client.core.calls = []
        self.clock.advance(self.sp.cache_time + 0.1)

        await self.sp.get_torrent_status('a', keys)
        await self.sp.get_torrents_status({'id': ['b']}, keys)

        assert client.core.calls == [(keys, True), (keys, True)]

    async def test_cache_matches_real_torrent_diff_baseline(self):
        status = {'key1': 1, 'key2': 2, 'key3': 3}
        core = TorrentCore({'a': status})
        self.patch(client, 'core', core)
        self.sp.torrents = {'a': [self.clock.seconds() - self.sp.cache_time - 1, {}]}
        self.sp.cache_times = {'a': {}}

        def assert_cache_matches_baseline():
            cached = self.sp.torrents['a'][1]
            baseline = core.torrents['a'].prev_status['session-1']
            for key in cached.keys() & baseline.keys():
                assert cached[key] == baseline[key], key

        # Another caller on this session seeds key2 into the daemon baseline.
        await core.get_torrent_status('a', ['key2'], True)
        self.clock.advance(self.sp.cache_time + 0.1)
        result = await self.sp.get_torrents_status({'id': ['a']}, ['key2', 'public'])
        assert result == {'a': {'key2': 2}}
        assert_cache_matches_baseline()

        self.clock.advance(self.sp.cache_time + 0.1)
        await self.sp.get_torrent_status('a', ['key1'])
        status['key1'] = 5
        self.clock.advance(self.sp.cache_time + 0.1)
        await self.sp.get_torrent_status('a', ['key1', 'key3'])
        assert_cache_matches_baseline()

        status['key1'] = 1
        self.clock.advance(self.sp.cache_time + 0.1)
        result = await self.sp.get_torrents_status({'id': ['a']}, ['key1'])
        assert result == {'a': {'key1': 1}}
        assert_cache_matches_baseline()
