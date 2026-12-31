from contextlib import contextmanager

from polyhost.device.keys import KeyCode, Modifier


def _slot_to_keycode(keycode_slot: int) -> int:
    """Inverse of keycode_to_mapping_idx: slot index (0-89) → raw keycode int."""
    if keycode_slot <= 79:
        return keycode_slot + KeyCode.KC_A.value
    elif keycode_slot <= 81:
        return keycode_slot - 80 + KeyCode.KC_NONUS_BACKSLASH.value
    else:
        return keycode_slot - 82 + KeyCode.KC_LEFT_CTRL.value


# The batch id of images no program switch maps (the agent cards,
# services/agents): older than every real batch, so a switch evicts them first.
ASIDE_BATCH = -1


class OverlayMRUCache:
    """
    Tracks which overlay images occupy which pool slots in the keyboard firmware.

    Slots 0..capacity-1; each is addressed by a (keycode, modifier) pair
    derived from its flat index. Capacity is
    DeviceSettings.OVERLAY_MAPPING_CAPACITY (600, firmware NUM_OVERLAY_SLOTS).

    Content key: (os.path.basename(filename), modifier.value, keycode).

    Aging is per batch: every overlay of one program switch shares an age, and
    eviction drains the oldest batch first. Outside ``batch()`` each
    ``get_or_allocate`` call is its own batch.
    """

    def __init__(self, capacity: int):
        self.capacity = capacity
        self._cache: dict[tuple, int] = {}
        self._next_free: int = 0
        self._slot_to_info: dict[int, tuple[str, int, int]] = {}
        self._bytes_to_slot: dict[bytes, int] = {}   # bytes_data → pool_slot
        self._slot_to_bytes: dict[int, bytes] = {}   # pool_slot → bytes_data
        self._slot_batch: dict[int, int] = {}        # pool_slot → batch_id
        self._current_batch: int = 0
        self._in_batch: bool = False
        self._version: int = 0                       # bumps on every state change
        self._transferred_mapping: dict[int, int] = {}  # accumulated display_idx → pool_slot
        # Slots that have held an image since the pool was last cleared. A new
        # cache stands for a cleared pool (the connect path clears it, and a
        # reboot empties it), so this starts empty. See slot_is_clean.
        self._written: set[int] = set()

    @property
    def version(self) -> int:
        """Monotonically-increasing counter for change detection (e.g. live UI)."""
        return self._version

    @property
    def transferred_mapping(self) -> dict[int, int]:
        """Accumulated display_idx → pool_slot of every mapping ever sent (later sends override earlier ones)."""
        return self._transferred_mapping

    def record_transferred_mapping(self, mapping: dict[int, int]) -> None:
        """Merge a freshly sent mapping into the accumulated history (for inspector UI)."""
        self._transferred_mapping.update(mapping)
        self._version += 1

    @contextmanager
    def batch(self):
        """Group every ``get_or_allocate`` inside the with-block under one age.
        Eviction during the batch will not touch slots from this batch unless
        every older batch has already been fully drained."""
        self._current_batch += 1
        was_in_batch = self._in_batch
        self._in_batch = True
        try:
            yield
        finally:
            self._in_batch = was_in_batch

    def get_or_allocate(self, content_key: tuple, full_path: str = "",
                        bytes_data: bytes | None = None) -> tuple[int | None, bool]:
        """
        Return (pool_slot, is_hit), or (None, False) when the pool is full of
        the current batch's own images.
        Hit: content_key already known, OR bytes_data identical to an existing slot.
        Miss: a new slot is allocated, evicting from the oldest other batch when
        full.

        ⚠️ A batch NEVER evicts its own slots: they are all mapped in this switch,
        so eviction would put a later image on an earlier key. The pool size is a hard limit
        per switch; the caller leaves the refused key blank. A refusal changes
        nothing.
        bytes_data enables cross-key dedup: identical images share one pool slot.
        full_path is stored for the visual inspector (optional for tests).
        """
        if not self._in_batch:
            self._current_batch += 1

        # Exact key hit, unless the image under that name has changed
        slot = self._key_hit(content_key, bytes_data)
        if slot is not None:
            self._slot_batch[slot] = self._current_batch
            self._version += 1
            return slot, True

        # Byte-level dedup: identical image already lives at another slot
        if bytes_data is not None and bytes_data in self._bytes_to_slot:
            slot = self._bytes_to_slot[bytes_data]
            self._cache[content_key] = slot
            self._slot_batch[slot] = self._current_batch
            self._version += 1
            return slot, True

        # True miss: allocate a fresh slot or evict the oldest batch
        if self._next_free < self.capacity:
            slot = self._next_free
            self._next_free += 1
        else:
            slot = self._evict_oldest_slot()
            if slot is None:
                return None, False

        self._cache[content_key] = slot
        self._slot_batch[slot] = self._current_batch
        if bytes_data is not None:
            self._bytes_to_slot[bytes_data] = slot
            self._slot_to_bytes[slot] = bytes_data
        if full_path:
            modifier_value = content_key[1] if len(content_key) > 1 else 0
            keycode = content_key[2] if len(content_key) > 2 else 0
            self._slot_to_info[slot] = (full_path, modifier_value, keycode)
        self._version += 1
        return slot, False

    def claim(self, content_key: tuple, bytes_data: bytes | None = None) -> bool:
        """Mark an image this switch will show as part of the current batch, if
        the pool already holds it. Allocates nothing; returns whether it held it.

        ⚠️ Called for EVERY image of a switch before the first
        ``get_or_allocate``, so a new image cannot evict a slot a later key of
        the same switch would hit (needless re-uploads).
        ``_evict_oldest_slot`` never picks a claimed slot. Same hit
        rules as ``get_or_allocate``: content key, then bytes."""
        slot = self._key_hit(content_key, bytes_data)
        if slot is None and bytes_data is not None:
            slot = self._bytes_to_slot.get(bytes_data)
        if slot is None:
            return False
        if self._slot_batch.get(slot) != self._current_batch:
            self._slot_batch[slot] = self._current_batch
            self._version += 1
        return True

    def _key_hit(self, content_key: tuple, bytes_data: bytes | None) -> int | None:
        """The slot ``content_key`` names, or None. ⚠️ A key whose image has
        CHANGED is not a hit: a file edited under the same name keeps its key,
        and the slot still holds the old pixels (review, CodeRabbit). The stale
        alias is dropped, so the bytes decide from there."""
        slot = self._cache.get(content_key)
        if slot is None:
            return None
        held = self._slot_to_bytes.get(slot)
        if bytes_data is not None and held is not None and held != bytes_data:
            del self._cache[content_key]
            self._version += 1
            return None
        return slot

    def slot_is_clean(self, slot: int) -> bool:
        """True while ``slot`` has never been written since the pool was cleared.

        ⚠️ A REUSED slot still holds its old image, and ROI uploads
        (``copy_rectangle_to_overlay_xy``) and plain uploads (skip all-zero
        segments) write only part of a frame, so the sender uses them for clean
        slots only. ``forget`` does not make a slot clean: a failed upload may
        have written part of it."""
        return slot not in self._written

    def mark_written(self, slot: int) -> None:
        """Record that an upload into ``slot`` has started."""
        self._written.add(slot)

    def forget(self, content_key: tuple) -> None:
        """Undo a just-recorded allocation whose image never reached the device.

        ``get_or_allocate`` records the slot before the upload; if the upload
        fails, the entry would be a permanent stale hit. Idempotent; a no-op for
        an unknown key or a dedup alias of a still-valid slot."""
        slot = self._cache.pop(content_key, None)
        if slot is None:
            return
        self._version += 1
        # If another content_key still maps to this slot (byte-dedup alias),
        # the slot is still valid — only this alias goes away.
        if slot in self._cache.values():
            return
        self._slot_batch.pop(slot, None)
        b = self._slot_to_bytes.pop(slot, None)
        if b is not None:
            self._bytes_to_slot.pop(b, None)
        self._slot_to_info.pop(slot, None)
        # Reclaim the index if it was the most recent fresh allocation, so the
        # pool doesn't leak a slot on every failure.
        if slot == self._next_free - 1:
            self._next_free -= 1

    def forget_slot(self, slot: int) -> None:
        """Forget EVERY key that maps to ``slot``: the image queued for it never
        reached the device.

        ``forget`` alone is not enough for an upload that is queued rather than
        sent at once (a PRC-coded image waiting for its report to fill): a
        later key with the same bytes dedups onto the slot in the meantime, and
        forgetting only the first key would leave that alias as a stale hit."""
        for key in [k for k, s in self._cache.items() if s == slot]:
            self.forget(key)

    def _evict_oldest_slot(self) -> int | None:
        """Pick a victim slot from the oldest batch that is not the current one,
        or None when every occupied slot belongs to the current batch (see
        `get_or_allocate`)."""
        candidates = {s: b for s, b in self._slot_batch.items()
                      if b != self._current_batch}
        if not candidates:
            return None
        victim = min(candidates, key=candidates.get)

        # Drop every alias key pointing at the victim slot
        for k in [k for k, v in self._cache.items() if v == victim]:
            del self._cache[k]
        del self._slot_batch[victim]
        if victim in self._slot_to_bytes:
            self._bytes_to_slot.pop(self._slot_to_bytes.pop(victim), None)
        self._slot_to_info.pop(victim, None)
        return victim

    def holds(self, content_key: tuple) -> int | None:
        """The slot ``content_key`` occupies, or None. Changes nothing (no aging)."""
        return self._cache.get(content_key)

    def rename_aside(self, content_key: tuple, new_key: tuple) -> int | None:
        """The owner of an aside image puts another one of its images into the same slot.
        None when the pool no longer holds the first one."""
        slot = self._cache.pop(content_key, None)
        if slot is not None:
            self._cache[new_key] = slot
            self._version += 1
        return slot

    def allocate_aside(self, content_key: tuple) -> int | None:
        """A slot for an image that no switch maps (an agent card), or None.

        The entry gets ASIDE_BATCH, so a program switch evicts it first; its
        owner checks ``holds()`` and allocates again. ⚠️ It never evicts the
        NEWEST switch's slots or another aside entry (owners would evict each
        other); with nothing to take it returns None. No byte dedup: an app image
        must not alias a card's slot."""
        slot = self._cache.get(content_key)
        if slot is not None:
            return slot
        if self._next_free < self.capacity:
            slot = self._next_free
            self._next_free += 1
        else:
            app = [b for b in self._slot_batch.values() if b != ASIDE_BATCH]
            newest = max(app) if app else None
            candidates = {s: b for s, b in self._slot_batch.items()
                          if b not in (ASIDE_BATCH, newest)}
            if not candidates:
                return None
            slot = min(candidates, key=candidates.get)
            for k in [k for k, v in self._cache.items() if v == slot]:
                del self._cache[k]
            del self._slot_batch[slot]
            if slot in self._slot_to_bytes:
                self._bytes_to_slot.pop(self._slot_to_bytes.pop(slot), None)
            self._slot_to_info.pop(slot, None)
        self._cache[content_key] = slot
        self._slot_batch[slot] = ASIDE_BATCH
        self._version += 1
        return slot

    def used_slots(self) -> int:
        """Number of pool slots currently occupied."""
        return len(self._slot_batch)

    def get_occupied_slots(self) -> set:
        """Set of pool slot indices currently holding a cached image."""
        return set(self._slot_batch.keys())

    def get_mru_info(self) -> dict[int, tuple]:
        """
        Returns {pool_slot: (full_path, modifier_value, keycode, mru_rank)} for
        every occupied slot that has display info. Slots from the same batch
        share a rank; rank 1 = oldest batch (next to evict), N = most-recent
        batch. The number of distinct ranks equals the number of live batches.
        """
        if not self._slot_batch:
            return {}
        sorted_batches = sorted(set(self._slot_batch.values()))
        batch_to_rank = {b: rank for rank, b in enumerate(sorted_batches, 1)}

        result = {}
        for slot, batch_id in self._slot_batch.items():
            info = self._slot_to_info.get(slot)
            if info:
                full_path, mod_val, kc = info
                result[slot] = (full_path, mod_val, kc, batch_to_rank[batch_id])
        return result

    def pool_slot_to_firmware_address(self, slot: int) -> tuple[int, Modifier]:
        """Convert a flat pool slot index to (keycode_int, Modifier) for HID send."""
        keycode_slot = slot % 90
        modifier_var = slot // 90
        return _slot_to_keycode(keycode_slot), Modifier(modifier_var)

    @staticmethod
    def display_flat_idx(keycode: int, modifier: Modifier) -> int:
        """
        Flat firmware index for a display position (keycode_int, modifier).
        Mirrors keycode_to_mapping_idx but accepts a raw int keycode.
        """
        if keycode > KeyCode.KC_APPLICATION.value:
            slot = keycode - KeyCode.KC_LEFT_CTRL.value + 82
        elif keycode > KeyCode.KC_NUM_LOCK.value:
            slot = keycode - KeyCode.KC_NONUS_BACKSLASH.value + 80
        else:
            slot = keycode - KeyCode.KC_A.value
        return slot + 90 * modifier.value

    def reset(self):
        """Clear all entries (call after device reconnect)."""
        self._cache.clear()
        self._slot_to_info.clear()
        self._bytes_to_slot.clear()
        self._slot_to_bytes.clear()
        self._slot_batch.clear()
        self._transferred_mapping.clear()
        self._written.clear()
        self._next_free = 0
        self._current_batch = 0
        self._in_batch = False
        self._version += 1
