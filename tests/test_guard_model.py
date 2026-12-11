"""Model-based tests for guard.py: the request-only invariant must survive
external meddling (Lidarr UI, library scans) and Plex deletions.

The model is a fake Lidarr: albums with track stats, artists with monitoring
flags, and a registry. Rules mutate it the way the real world does; after every
guard run the state must satisfy the invariant, and a second run must do nothing.
"""

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    invariant,
    rule,
    run_state_machine_as_test,
)

import guard


def album(album_id, total=3, have=0, monitored=True):
    return {
        "id": album_id,
        "title": f"Album {album_id}",
        "monitored": monitored,
        "statistics": {"trackCount": total, "trackFileCount": have},
    }


def artist(artist_id, monitored=True):
    return {
        "id": artist_id,
        "artistName": f"Artist {artist_id}",
        "monitored": monitored,
        "monitorNewItems": "all",
    }


class LidarrModel(RuleBasedStateMachine):
    def __init__(self):
        super().__init__()
        self.registry = {"albums": {}}
        self.albums = {}
        self.artists = {}
        self.dirty = True

    def ensure(self, album_id):
        if album_id not in self.albums:
            self.albums[album_id] = album(album_id, monitored=False)
            self.artists[album_id] = artist(album_id, monitored=False)

    @rule(album_id=st.integers(min_value=1, max_value=4))
    def request(self, album_id):
        self.ensure(album_id)
        self.albums[album_id]["monitored"] = True
        self.artists[album_id]["monitored"] = True
        self.registry["albums"][str(album_id)] = {
            "artistId": album_id,
            "delivered": False,
        }
        self.dirty = True

    @rule(album_id=st.integers(min_value=1, max_value=4))
    def finish_download(self, album_id):
        self.ensure(album_id)
        stats = self.albums[album_id]["statistics"]
        stats["trackFileCount"] = stats["trackCount"]
        self.dirty = True

    @rule(album_id=st.integers(min_value=1, max_value=4))
    def files_disappear(self, album_id):
        # e.g. deleted from Plex and Lidarr rescanned the folder
        self.ensure(album_id)
        self.albums[album_id]["statistics"]["trackFileCount"] = 0
        self.dirty = True

    @rule(album_id=st.integers(min_value=1, max_value=4))
    def meddle_in_lidarr_ui(self, album_id):
        # user (or a library import) marks things monitored behind our back
        self.ensure(album_id)
        self.albums[album_id]["monitored"] = True
        self.artists[album_id]["monitored"] = True
        self.artists[album_id]["monitorNewItems"] = "all"
        self.dirty = True

    @rule()
    def run_guard(self):
        result = guard.plan(
            self.registry, list(self.albums.values()), list(self.artists.values())
        )
        for entry, want in result["artist_changes"]:
            entry["monitored"] = want
            entry["monitorNewItems"] = "none"
        for entry, want in result["album_changes"]:
            entry["monitored"] = want
        for album_id in result["completed"]:
            self.registry["albums"][str(album_id)]["delivered"] = True

        self.dirty = False

        again = guard.plan(
            self.registry, list(self.albums.values()), list(self.artists.values())
        )
        assert not again["artist_changes"], "guard is not idempotent for artists"
        assert not again["album_changes"], "guard is not idempotent for albums"
        assert not again["completed"], "guard marked the same album delivered twice"

    @invariant()
    def state_is_consistent(self):
        if self.dirty:
            return
        entries = self.registry["albums"]
        pending = {
            album_id
            for key, entry in entries.items()
            for album_id in (int(key),)
            if album_id in self.albums
            and not entry.get("delivered")
            and not guard.album_is_complete(self.albums[album_id])
        }
        wanted_artists = {
            entry["artistId"] for key, entry in entries.items() if int(key) in pending
        }

        for album_id, entry in self.albums.items():
            assert entry["monitored"] == (album_id in pending), (
                f"album {album_id} monitored={entry['monitored']} pending={album_id in pending}"
            )
        for artist_id, entry in self.artists.items():
            assert entry["monitored"] == (artist_id in wanted_artists), (
                f"artist {artist_id} monitored={entry['monitored']}"
            )
            assert entry["monitorNewItems"] == "none", "artist keeps monitoring new items"

        for key, entry in entries.items():
            if entry.get("delivered"):
                assert not self.albums[int(key)]["monitored"], (
                    f"delivered album {key} was monitored again"
                )


def test_guard_model():
    run_state_machine_as_test(
        LidarrModel,
        settings=settings(max_examples=60, stateful_step_count=25, deadline=None),
    )


def test_delivered_album_is_never_rearmed():
    """Deleting a delivered album from Plex must not cause a second download."""
    registry = {"albums": {"7": {"artistId": 3, "delivered": False}}}
    albums = [album(7, total=2, have=2, monitored=True)]
    artists = [artist(3, monitored=True)]

    first = guard.plan(registry, albums, artists)
    assert first["completed"] == {7}
    assert not first["pending"]
    assert (albums[0], False) in first["album_changes"]

    # guard marks it delivered and unmonitors it
    registry["albums"]["7"]["delivered"] = True
    albums[0]["monitored"] = False

    # the user deletes it from Plex and Lidarr rescans: zero files again
    albums[0]["statistics"]["trackFileCount"] = 0

    second = guard.plan(registry, albums, artists)
    assert second["pending"] == set()
    assert second["album_changes"] == []
    assert second["completed"] == set()


def test_album_outside_the_registry_is_unmonitored():
    albums = [album(99, monitored=True)]
    artists = [artist(99, monitored=True)]
    result = guard.plan({"albums": {}}, albums, artists)
    assert result["pending"] == set()
    assert (albums[0], False) in result["album_changes"]
    assert (artists[0], False) in result["artist_changes"]


def test_registry_entry_without_lidarr_album_is_ignored():
    registry = {"albums": {"123": {"artistId": 1, "delivered": False}}}
    result = guard.plan(registry, [], [])
    assert result["pending"] == set()
    assert result["completed"] == set()
    assert result["album_changes"] == []
