"""Project-local artifact identity, provenance, and manifest storage facade."""

import json
import os
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from lib.artifacts.manifest_read_cache import (
    MANIFEST_READ_CACHE_PROJECT_LIMIT,
    ManifestReadCache,
    bind_manifest_read_cache,
    get_manifest_read_cache,
    set_manifest_read_cache,
)
from lib.artifacts.manifest_storage import (
    MANIFEST_OPEN_RACE_RETRIES,
    MANIFEST_REPLACE_RETRY_DELAYS_SECONDS,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.manifest_types import (
    ARCHIVE_MANIFEST_SCHEMA_VERSION,
    CONTENT_FACT_ARTIFACT_KINDS,
    FINAL_CUT_SUBTITLE_MODES,
    HASH_ALGORITHM,
    LOCK_FILENAME,
    LOCK_TIMEOUT_SECONDS,
    MANIFEST_FILENAME,
    MANIFEST_SCHEMA_VERSION,
    NARRATION_VERSIONS,
    PROJECT_LEVEL_ARTIFACT_KINDS,
    ArtifactBasis,
    ArtifactBasisDescriptor,
    ArtifactBlocker,
    ArtifactComparison,
    ArtifactContentFacts,
    ArtifactInputClaim,
    ArtifactKey,
    ArtifactKeyParts,
    ArtifactKind,
    ArtifactManifestAdapter,
    ArtifactManifestArchiveSnapshot,
    ArtifactManifestEntry,
    ArtifactManifestError,
    ArtifactManifestSnapshot,
    ArtifactObservation,
    ArtifactRegistrationError,
    ArtifactStatus,
    assert_unique_artifact_paths,
    compose_video_artifact_basis,
    decode_artifact_key_parts,
    decode_artifact_manifest_payload,
    encode_artifact_key_parts,
    encode_artifact_manifest_payload,
    encode_optional_entries,
    encode_target_entries,
    entries_match,
    normalize_artifact_path,
    same_entry_records,
)


@dataclass(frozen=True, slots=True)
class ArtifactEntryRekeyPlan:
    """Preflighted, whole-Manifest claim rekey used by identity transactions."""

    adapter: ArtifactManifestAdapter
    before: Mapping[ArtifactKey, ArtifactManifestEntry | None]
    after: Mapping[ArtifactKey, ArtifactManifestEntry | None]
    changed: bool

    def commit(self) -> bool:
        """Commit the rekey; returns whether the Manifest changed."""
        if not self.changed:
            return False
        try:
            changed = self.adapter.replace_entries_if_matches_atomically(
                expected=self.before,
                replacements=self.after,
            )
        except BaseException as original_error:
            try:
                restored = self.adapter.replace_entries_if_matches_atomically(
                    expected=self.after,
                    replacements=self.before,
                )
                if not restored and not entries_match(self.adapter, self.before):
                    raise ArtifactManifestError("artifact claim rekey did not leave a recoverable state")
            except BaseException as rollback_error:
                rollback_error.__cause__ = original_error
                raise RuntimeError("artifact claim rekey failed and rollback was incomplete") from rollback_error
            raise
        if not changed:
            raise ArtifactManifestError("artifact claims changed after the rekey preflight")
        return True


class ArtifactManifest:
    """Register and compare canonical artifact bases through one storage seam."""

    def __init__(self, adapter: ArtifactManifestAdapter) -> None:
        self._adapter = adapter

    def register(self, key: ArtifactKey, *, artifact_path: str, basis: ArtifactBasis) -> bool:
        return self.register_descriptor(
            key,
            artifact_path=artifact_path,
            basis=ArtifactBasisDescriptor.from_basis(basis),
        )

    def register_descriptor(
        self,
        key: ArtifactKey,
        *,
        artifact_path: str,
        basis: ArtifactBasisDescriptor,
    ) -> bool:
        """Register source evidence frozen before the formal artifact commit.

        Checkpoints and version metadata intentionally carry only strict
        descriptors. Accepting that portable form avoids reconstructing or
        guessing the original input payload during resume and restore.
        """

        normalized_path, content = observe_registered_artifact(self._adapter, key, artifact_path)
        return self._adapter.put_entry(
            key,
            ArtifactManifestEntry(artifact_path=normalized_path, basis_digest=basis.digest, content=content),
        )

    def register_descriptor_transactionally(
        self,
        key: ArtifactKey,
        *,
        artifact_path: str,
        basis: ArtifactBasisDescriptor,
    ) -> bool:
        """Register a descriptor while restoring the exact prior entry on error."""

        previous = self._adapter.get_entry(key)
        expected = ArtifactManifestEntry(
            artifact_path=normalize_artifact_path(artifact_path),
            basis_digest=basis.digest,
        )
        try:
            return self.register_descriptor(key, artifact_path=artifact_path, basis=basis)
        except BaseException as original_error:
            try:
                current = self._adapter.get_entry(key)
                if current == expected:
                    if previous is None:
                        self._adapter.delete_entry(key)
                    else:
                        self._adapter.put_entry(key, previous)
            except BaseException as rollback_error:
                rollback_error.__cause__ = original_error
                raise RuntimeError("artifact basis registration failed and rollback was incomplete") from rollback_error
            raise

    def register_entry_transactionally(
        self,
        key: ArtifactKey,
        entry: ArtifactManifestEntry,
    ) -> bool:
        """Register an already resolved target entry with exact rollback.

        Target-state resolvers sometimes possess only a frozen digest (for
        example a selected paid-media version), not the complete basis payload.
        This seam preserves the same artifact-presence and rollback guarantees
        without inventing a synthetic basis kind merely to carry that digest.
        """

        encode_target_entries({key: entry})
        normalized_path, content = observe_registered_artifact(self._adapter, key, entry.artifact_path)
        expected = ArtifactManifestEntry(
            artifact_path=normalized_path, basis_digest=entry.basis_digest, content=content
        )
        previous = self._adapter.get_entry(key)
        try:
            return self._adapter.put_entry(key, expected)
        except BaseException as original_error:
            try:
                current = self._adapter.get_entry(key)
                if current == expected:
                    if previous is None:
                        self._adapter.delete_entry(key)
                    else:
                        self._adapter.put_entry(key, previous)
            except BaseException as rollback_error:
                rollback_error.__cause__ = original_error
                raise RuntimeError("artifact entry registration failed and rollback was incomplete") from rollback_error
            raise

    def forget_entry_transactionally(self, key: ArtifactKey) -> bool:
        """Remove one current claim with exact rollback on storage failure."""

        previous = self._adapter.get_entry(key)
        if previous is None:
            return False
        try:
            return self._adapter.delete_entry(key)
        except BaseException as original_error:
            try:
                if self._adapter.get_entry(key) is None:
                    self._adapter.put_entry(key, previous)
            except BaseException as rollback_error:
                rollback_error.__cause__ = original_error
                raise RuntimeError("artifact entry removal failed and rollback was incomplete") from rollback_error
            raise

    def forget_entries_transactionally(self, keys: Sequence[ArtifactKey]) -> bool:
        """Remove a set of claims through one scoped compare-and-swap commit."""

        unique = tuple(dict.fromkeys(keys))
        before = {key: entry for key in unique if (entry := self._adapter.get_entry(key)) is not None}
        if not before:
            return False
        return ArtifactEntryRekeyPlan(
            adapter=self._adapter,
            before=before,
            after=dict.fromkeys(before),
            changed=True,
        ).commit()

    def plan_entry_rekey(
        self,
        source_key: ArtifactKey,
        target_key: ArtifactKey,
        *,
        artifact_path_rewrites: Mapping[str, str] | None = None,
    ) -> ArtifactEntryRekeyPlan:
        """Preflight an identity rename without reconstructing its frozen basis.

        The source claim's digest is immutable evidence.  Only the key and a
        caller-proven formal path move are changed.  A target claim is a hard
        collision: silently replacing it could attach another artifact's basis
        to the renamed identity.
        """

        rewrites = {
            normalize_artifact_path(source): normalize_artifact_path(target)
            for source, target in (artifact_path_rewrites or {}).items()
        }
        source_entry = self._adapter.get_entry(source_key)
        if source_key == target_key:
            if source_entry is None:
                return ArtifactEntryRekeyPlan(self._adapter, {}, {}, False)
            replacement = replace(
                source_entry, artifact_path=rewrites.get(source_entry.artifact_path, source_entry.artifact_path)
            )
            if replacement == source_entry:
                return ArtifactEntryRekeyPlan(self._adapter, {}, {}, False)
            return ArtifactEntryRekeyPlan(
                self._adapter,
                {source_key: source_entry},
                {source_key: replacement},
                True,
            )

        target_entry = self._adapter.get_entry(target_key)
        if target_entry is not None:
            raise ArtifactManifestError(f"artifact claim already exists for target key: {target_key.encode()}")
        if source_entry is None:
            return ArtifactEntryRekeyPlan(self._adapter, {}, {}, False)
        replacement = replace(
            source_entry, artifact_path=rewrites.get(source_entry.artifact_path, source_entry.artifact_path)
        )
        return ArtifactEntryRekeyPlan(
            self._adapter,
            {source_key: source_entry, target_key: None},
            {source_key: None, target_key: replacement},
            True,
        )

    def compare(self, key: ArtifactKey, *, artifact_path: str, basis: ArtifactBasis) -> ArtifactComparison:
        return self.compare_entry(
            key,
            artifact_path=artifact_path,
            expected=ArtifactManifestEntry(
                artifact_path=artifact_path,
                basis_digest=basis.digest,
            ),
        )

    def compare_entry(
        self,
        key: ArtifactKey,
        *,
        artifact_path: str,
        expected: ArtifactManifestEntry | None,
        entries: Mapping[ArtifactKey, ArtifactManifestEntry] | None = None,
    ) -> ArtifactComparison:
        """Compare against a canonical target that may carry only a frozen digest.

        ``entries`` is a Manifest snapshot already read for the whole request; without
        it the claim is read from storage.
        """

        return self.compare_observed_entry(
            key,
            observation=self._adapter.inspect_artifact(artifact_path),
            expected=expected,
            entries=entries,
        )

    def compare_observed_entry(
        self,
        key: ArtifactKey,
        *,
        observation: ArtifactObservation,
        expected: ArtifactManifestEntry | None,
        entries: Mapping[ArtifactKey, ArtifactManifestEntry] | None = None,
    ) -> ArtifactComparison:
        """:meth:`compare_entry` on an inspection the caller already made in this request."""

        if observation.blocker is not None:
            return ArtifactComparison(
                status=ArtifactStatus.BLOCKED,
                artifact_path=observation.artifact_path,
                blocker=observation.blocker,
            )
        if not observation.present:
            return ArtifactComparison(status=ArtifactStatus.MISSING, artifact_path=observation.artifact_path)
        try:
            entry = self._adapter.get_entry(key) if entries is None else entries.get(key)
        except ArtifactManifestError as exc:
            blocker = ArtifactBlocker(
                code="manifest_unreadable",
                path=observation.artifact_path,
                detail=str(exc),
            )
            return ArtifactComparison(
                status=ArtifactStatus.BLOCKED,
                artifact_path=observation.artifact_path,
                blocker=blocker,
            )
        if entry is None:
            return ArtifactComparison(status=ArtifactStatus.MISSING, artifact_path=observation.artifact_path)
        if entry.artifact_path != observation.artifact_path:
            return ArtifactComparison(status=ArtifactStatus.MISSING, artifact_path=observation.artifact_path)
        normalized_expected = (
            None
            if expected is None
            else ArtifactManifestEntry(
                artifact_path=normalize_artifact_path(expected.artifact_path),
                basis_digest=expected.basis_digest,
            )
        )
        status = ArtifactStatus.CURRENT if entry == normalized_expected else ArtifactStatus.STALE
        return ArtifactComparison(status=status, artifact_path=observation.artifact_path)


def observe_registered_artifact(
    adapter: ArtifactManifestAdapter,
    key: ArtifactKey,
    artifact_path: str,
) -> tuple[str, ArtifactContentFacts | None]:
    """Admit one formal file for registration and read its content facts when its kind records them.

    Every registration entry point goes through here, so video and audio claims
    carry the facts of the exact file version that was admitted.
    """

    records_content = key.kind in CONTENT_FACT_ARTIFACT_KINDS
    observation = (adapter.inspect_artifact_content if records_content else adapter.inspect_artifact)(artifact_path)
    if observation.blocker is not None:
        raise ArtifactRegistrationError(observation.blocker.detail)
    if not observation.present:
        raise ArtifactRegistrationError(f"artifact is not present: {observation.artifact_path}")
    content = None
    if observation.content_digest is not None and observation.file_stat is not None:
        content = ArtifactContentFacts(
            digest=observation.content_digest,
            size=observation.file_stat.st_size,
            mtime_ns=observation.file_stat.st_mtime_ns,
        )
    return observation.artifact_path, content


class InMemoryArtifactManifestAdapter:
    """Thread-safe in-memory adapter for isolated domain tests and ephemeral callers."""

    def __init__(self, *, artifacts: set[str] | None = None) -> None:
        self._lock = threading.RLock()
        self._entries: dict[str, ArtifactManifestEntry] = {}
        self._artifacts = {normalize_artifact_path(path) for path in artifacts or set()}

    def inspect_artifact(self, artifact_path: str) -> ArtifactObservation:
        try:
            normalized = normalize_artifact_path(artifact_path)
        except ValueError as exc:
            blocker = ArtifactBlocker(code="artifact_path_invalid", path=str(artifact_path), detail=str(exc))
            return ArtifactObservation(artifact_path=str(artifact_path), present=False, blocker=blocker)
        with self._lock:
            return ArtifactObservation(artifact_path=normalized, present=normalized in self._artifacts)

    def inspect_artifact_content(self, artifact_path: str) -> ArtifactObservation:
        return self.inspect_artifact(artifact_path)

    def get_entry(self, key: ArtifactKey) -> ArtifactManifestEntry | None:
        with self._lock:
            return self._entries.get(key.encode())

    def snapshot_entries(self) -> Mapping[ArtifactKey, ArtifactManifestEntry]:
        with self._lock:
            return {ArtifactKey.decode(encoded): entry for encoded, entry in self._entries.items()}

    def put_entry(self, key: ArtifactKey, entry: ArtifactManifestEntry) -> bool:
        with self._lock:
            encoded = key.encode()
            if same_entry_records({encoded: self._entries.get(encoded)}, {encoded: entry}):
                return False
            updated = {**self._entries, encoded: entry}
            assert_unique_artifact_paths(updated)
            self._entries = updated
            return True

    def delete_entry(self, key: ArtifactKey) -> bool:
        with self._lock:
            return self._entries.pop(key.encode(), None) is not None

    def replace_entries_if_matches_atomically(
        self,
        *,
        expected: Mapping[ArtifactKey, ArtifactManifestEntry | None],
        replacements: Mapping[ArtifactKey, ArtifactManifestEntry | None],
    ) -> bool:
        encoded_expected = encode_optional_entries(expected)
        encoded_replacements = encode_optional_entries(replacements)
        with self._lock:
            if any(self._entries.get(key) != entry for key, entry in encoded_expected.items()):
                return False
            updated = dict(self._entries)
            for key, entry in encoded_replacements.items():
                if entry is None:
                    updated.pop(key, None)
                else:
                    updated[key] = entry
            if same_entry_records(updated, self._entries):
                return False
            assert_unique_artifact_paths(updated)
            self._entries = updated
            return True

    def replace_snapshot_if_matches_atomically(
        self,
        *,
        expected: Mapping[ArtifactKey, ArtifactManifestEntry],
        replacement: Mapping[ArtifactKey, ArtifactManifestEntry],
    ) -> bool:
        encoded_expected = encode_target_entries(expected)
        encoded_replacement = encode_target_entries(replacement)
        assert_unique_artifact_paths(encoded_replacement)
        with self._lock:
            if self._entries != encoded_expected:
                return False
            self._entries = encoded_replacement
            return True

    def replace_entries_atomically(
        self,
        entries: Mapping[ArtifactKey, ArtifactManifestEntry],
    ) -> bool:
        encoded = encode_target_entries(entries)
        assert_unique_artifact_paths(encoded)
        with self._lock:
            if same_entry_records(self._entries, encoded):
                return False
            self._entries = encoded
            return True


__all__ = [
    "ARCHIVE_MANIFEST_SCHEMA_VERSION",
    "CONTENT_FACT_ARTIFACT_KINDS",
    "FINAL_CUT_SUBTITLE_MODES",
    "HASH_ALGORITHM",
    "LOCK_FILENAME",
    "LOCK_TIMEOUT_SECONDS",
    "MANIFEST_FILENAME",
    "MANIFEST_OPEN_RACE_RETRIES",
    "MANIFEST_READ_CACHE_PROJECT_LIMIT",
    "MANIFEST_REPLACE_RETRY_DELAYS_SECONDS",
    "MANIFEST_SCHEMA_VERSION",
    "NARRATION_VERSIONS",
    "PROJECT_LEVEL_ARTIFACT_KINDS",
    "ArtifactBasis",
    "ArtifactBasisDescriptor",
    "ArtifactBlocker",
    "ArtifactComparison",
    "ArtifactContentFacts",
    "ArtifactEntryRekeyPlan",
    "ArtifactInputClaim",
    "ArtifactKey",
    "ArtifactKeyParts",
    "ArtifactKind",
    "ArtifactManifest",
    "ArtifactManifestAdapter",
    "ArtifactManifestArchiveSnapshot",
    "ArtifactManifestEntry",
    "ArtifactManifestError",
    "ArtifactManifestSnapshot",
    "ArtifactObservation",
    "ArtifactRegistrationError",
    "ArtifactStatus",
    "InMemoryArtifactManifestAdapter",
    "ManifestReadCache",
    "Path",
    "ProjectArtifactManifestAdapter",
    "bind_manifest_read_cache",
    "compose_video_artifact_basis",
    "decode_artifact_key_parts",
    "decode_artifact_manifest_payload",
    "encode_artifact_key_parts",
    "encode_artifact_manifest_payload",
    "get_manifest_read_cache",
    "json",
    "normalize_artifact_path",
    "observe_registered_artifact",
    "os",
    "same_entry_records",
    "set_manifest_read_cache",
]
