# SPDX-FileCopyrightText: 2016-2026 Lari Natri <lari.natri@iki.fi>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Plan and deploy edition groups and independent assets from a run inventory."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import re
import shutil
from pathlib import Path

from . import constants as c
from .config import Config
from .constants import MULTIKEY_INDEX_MAX_BYTES
from .multikey_publish import install_files, owned_ranges, remove_legacy_outputs
from .resultlist import (Artifact, ArtifactKind, CompanionReceipt, InventoryFile,
                         InventorySnapshot, OrdinaryReceipt, UnrecognizedLine, file_sha256)
from .ui import UI
from .util import ensure_dir, files_are_identical, sync_tree
from .variants import VARIANTS


@dataclass(frozen=True)
class RejectedEdition:
    """A strict rejection that may be retryable if its inventory is complete."""

    name: str
    reason: str
    retryable: bool


@dataclass
class DeploymentResult:
    """Edition outcomes, or a blocker that prevented even trying to deploy."""

    installed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)
    rejected: list[RejectedEdition] = field(default_factory=list)
    blocked: bool = False

    @property
    def successful(self) -> bool:
        """Intentional exclusions and byte-identical editions are not failures."""
        return not self.blocked and not self.rejected


class _IncompleteInventory(ValueError):
    """A retry under the same requirements needs a new build inventory."""


_EDITION_SUFFIXES = {
    ArtifactKind.PDF: ".pdf",
    ArtifactKind.JSON: ".json",
    ArtifactKind.INDEX: "_MULTIKEY_RANGES.json",
}
_RANGE_NAME = re.compile(r"(.+)_MULTIKEY_RANGE_[1-9][0-9]*-[1-9][0-9]*\.pdf")


@dataclass(frozen=True)
class _EditionPolicy:
    require_json: bool
    require_multikey: bool

    @property
    def strict(self) -> bool:
        return self.require_json or self.require_multikey

    def check_receipt(self, receipt: OrdinaryReceipt | None, *, has_pdf: bool,
                      has_json: bool, has_index: bool) -> None:
        """Verify eligibility from this edition's inventoried variant, not current build settings."""
        if not has_pdf:
            raise _IncompleteInventory("ordinary PDF missing from this run's inventory")
        if receipt is None:
            raise _IncompleteInventory("no edition receipt in this run's inventory")
        variant = receipt.variant
        if variant is None:
            return
        if variant not in VARIANTS:
            raise _IncompleteInventory("unknown variant in this run's edition receipt")
        missing = []
        if self.require_json and not has_json:
            missing.append("ordinary JSON")
        if self.require_multikey and "multikey" in VARIANTS[variant].editions and not has_index:
            missing.append("multikey package")
        if missing:
            raise _IncompleteInventory(f"required {' and '.join(missing)} missing from this run's inventory")


@dataclass
class _EditionGroup:
    """The advertised artifacts belonging to one ordinary PDF stem."""

    stem: str
    kinds: set[ArtifactKind] = field(default_factory=set)
    ranges: set[str] = field(default_factory=set)

    @property
    def pdf_name(self) -> str:
        return self.stem + ".pdf"


@dataclass
class _EditionPlan:
    """Ordered replacements and validated identities for one rollback operation."""

    group: _EditionGroup
    files: list[tuple[Path, Path]] = field(default_factory=list)
    expected: dict[Path, str] = field(default_factory=dict)
    index_destination: Path | None = None


def _reject(ui: UI, result: DeploymentResult, name: str, error: Exception) -> None:
    """Report a validation failure without preventing other editions from deploying."""
    result.rejected.append(RejectedEdition(name, str(error), not isinstance(error, _IncompleteInventory)))
    ui.nodeploy_line(f"{name} not deployed: {error}")


def _edition_groups(ui: UI, artifacts: tuple[Artifact, ...], policy: _EditionPolicy,
                    result: DeploymentResult) -> dict[str, _EditionGroup]:
    """Classify edition artifacts once, ignoring legacy full layered PDFs."""
    groups: dict[str, _EditionGroup] = {}
    for artifact in artifacts:
        kind, name = artifact.kind, artifact.name
        suffix = _EDITION_SUFFIXES.get(kind)
        if suffix is None and kind != ArtifactKind.RANGE:
            continue
        stem = None
        if name and Path(name).name == name and "\0" not in name:
            if kind == ArtifactKind.RANGE:
                match = _RANGE_NAME.fullmatch(name)
                if match is None:
                    continue
                stem = match[1]
            elif suffix is not None and name.endswith(suffix):
                stem = name.removesuffix(suffix)
        if not stem:
            if policy.strict:
                _reject(ui, result, name, _IncompleteInventory("invalid edition filename"))
            elif c.NODEPLOY_FNAMEPART in name:
                ui.nodeploy_line(f"{name} not deployed due to filename")
            elif kind == ArtifactKind.INDEX:
                raise ValueError(f"Invalid MULTIKEY entry point in inventory: {name}")
            elif kind != ArtifactKind.RANGE:
                ui.warning_line(f"Skipping invalid edition filename: {name}")
            continue
        group = groups.setdefault(stem, _EditionGroup(stem))
        group.kinds.add(kind)
        if kind == ArtifactKind.RANGE:
            group.ranges.add(name)
    return groups


def _receipt_fingerprint(path: Path, digest: str | None) -> str:
    """Reject an absent or malformed fingerprint even if the file is also missing."""
    if digest is None or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise _IncompleteInventory(f"no valid fingerprint for {path.name} in this run's receipt")
    return digest


def _verify_artifact(path: Path, digest: str | None) -> str:
    """Check that the source still matches its run receipt."""
    digest = _receipt_fingerprint(path, digest)
    if file_sha256(path) != digest:
        raise ValueError(f"{path.name} does not match this run's edition receipt")
    return digest


def _plan_edition(ui: UI, cfg: Config, group: _EditionGroup, policy: _EditionPolicy,
                  receipt: OrdinaryReceipt | None, companion: CompanionReceipt | None) -> _EditionPlan:
    """Plan an edition without modifying deployment destinations."""
    result_dir = cfg.runtime.project_paths.result_dir
    deploy_dir = cfg.deploy_dir
    pdf = result_dir / group.pdf_name
    json_name = group.stem + ".json"
    metadata = result_dir / c.RESULT_JSON_SUBDIRNAME / json_name
    has_pdf = ArtifactKind.PDF in group.kinds
    has_json = ArtifactKind.JSON in group.kinds
    has_index = ArtifactKind.INDEX in group.kinds
    plan = _EditionPlan(group)

    if policy.strict:
        policy.check_receipt(receipt, has_pdf=has_pdf, has_json=has_json, has_index=has_index)
        assert receipt is not None
        plan.expected[pdf] = _verify_artifact(pdf, receipt.pdf_sha256)

    def accessible(source: Path) -> bool:
        # Legacy ordinary outputs need not come in pairs. A missing companion
        # JSON does not make an otherwise complete range family unusable.
        if source.is_file():
            return True
        ui.warning_line(f"Could not access {source} for deployment")
        return False

    if has_pdf and (policy.strict or has_index or accessible(pdf)):
        plan.files.append((pdf, deploy_dir / group.pdf_name))

    if has_index:
        from .multikey_ranges import validate_index

        if not has_pdf:
            raise _IncompleteInventory(f"MULTIKEY canonical PDF missing from inventory: {pdf.name}")
        index_name = group.stem + _EDITION_SUFFIXES[ArtifactKind.INDEX]
        index = result_dir / c.RESULT_MULTIKEY_SUBDIRNAME / index_name
        receipt_digest = (_receipt_fingerprint(index, companion.index_sha256 if companion else None)
                          if policy.strict else None)
        with index.open("rb") as stream:
            index_bytes = stream.read(MULTIKEY_INDEX_MAX_BYTES + 1)
        if len(index_bytes) > MULTIKEY_INDEX_MAX_BYTES:
            raise ValueError(f"MULTIKEY index exceeds {MULTIKEY_INDEX_MAX_BYTES:,} bytes")
        index_digest = hashlib.sha256(index_bytes).hexdigest()
        if receipt_digest is not None and receipt_digest != index_digest:
            raise ValueError(f"{index.name} does not match this run's edition receipt")
        data = json.loads(index_bytes.decode("utf-8"))
        validate_index(data, index, pdf)
        canonical_digest = data["canonical"]["sha256"]
        if policy.strict and plan.expected[pdf] != canonical_digest:
            raise ValueError(f"{pdf.name} does not match this run's edition receipt")
        plan.expected.update({pdf: canonical_digest, index: index_digest})
        destination = deploy_dir / c.DEPLOY_MULTIKEY_SUBDIRNAME
        for entry in data["ranges"]:
            name = entry["file"]
            if name not in group.ranges:
                raise _IncompleteInventory(f"MULTIKEY range missing from inventory: {name}")
            source = index.parent / name
            plan.expected[source] = entry["sha256"]
            plan.files.append((source, destination / name))
        plan.index_destination = destination / index_name
        plan.files.append((index, plan.index_destination))

    if has_json and (policy.strict or accessible(metadata)):
        if policy.strict:
            metadata_receipt = companion if has_index else receipt
            plan.expected[metadata] = _verify_artifact(metadata, metadata_receipt.json_sha256 if metadata_receipt else None)
        elif has_index:
            # Recorded package metadata must be readable during preflight and
            # must not change between preflight and installation.
            plan.expected[metadata] = file_sha256(metadata)
        plan.files.append((metadata, deploy_dir / c.DEPLOY_JSON_SUBDIRNAME / json_name))
    return plan


def _install_edition(ui: UI, cfg: Config, plan: _EditionPlan, policy: _EditionPolicy,
                     result: DeploymentResult) -> int:
    """Install one group and return the legacy count of identical standalone files."""
    index = plan.index_destination
    operations = plan.files
    skipped = 0
    metadata_dir = cfg.deploy_dir / c.DEPLOY_JSON_SUBDIRNAME
    if not policy.strict:
        # Keep the legacy per-file notices/count for ordinary outputs. A package
        # keeps its whole operation list so linked JSON shares its rollback.
        operations = []
        for source, target in plan.files:
            if (index is None or target.parent == metadata_dir) and _identical(source, target):
                skipped += 1
            else:
                operations.append((source, target))

    obsolete = ()
    if index is not None:
        destinations = {target.name for _, target in operations if target.parent == index.parent}
        obsolete = tuple(index.parent / name for name in sorted(owned_ranges(index) - destinations))
    changed = install_files(plan.files if index is not None else operations,
                            expected=plan.expected, obsolete=obsolete)
    if index is not None:
        removed = remove_legacy_outputs(index.parent, metadata_dir, plan.group.stem)
        changed = changed or removed
    outcomes = result.installed if changed else result.unchanged
    outcomes.append(plan.group.pdf_name)
    if changed or not policy.strict:
        for _, target in operations:
            if index is None or target == index or target.parent == metadata_dir:
                ui.deploy_line(str(target.relative_to(cfg.deploy_dir)))
    return skipped


_COMMON_DIRS = {
    ArtifactKind.COMMON_ICON: c.DEPLOY_COMMONICON_SUBDIRNAME,
    ArtifactKind.COMMON_SOCIAL: c.DEPLOY_COMMONSOCIAL_SUBDIRNAME,
    ArtifactKind.COMMON_METADATA: c.DEPLOY_COMMONMETADATA_SUBDIRNAME,
    ArtifactKind.COMMON_OTHER: c.DEPLOY_COMMONOTHER_SUBDIRNAME,
}
_ANCILLARY_DIRS = {
    ArtifactKind.PRINTOUT: (c.RESULT_PRINTOUT_SUBDIRNAME, c.DEPLOY_PRINTOUT_SUBDIRNAME),
    ArtifactKind.IMAGE: (c.RESULT_IMAGE_SUBDIRNAME, c.DEPLOY_IMAGE_SUBDIRNAME),
    ArtifactKind.MIDI: (c.RESULT_MIDI_SUBDIRNAME, c.DEPLOY_MIDI_SUBDIRNAME),
    ArtifactKind.AUDIO: (c.RESULT_AUDIO_SUBDIRNAME, c.DEPLOY_AUDIO_SUBDIRNAME),
}


def _identical(source: Path, target: Path) -> bool:
    """A comparison failure should not prevent attempting the legacy copy."""
    if target.exists():
        try:
            return files_are_identical(source, target)
        except Exception:
            pass
    return False


def _deploy_ancillary(ui: UI, cfg: Config, artifacts: tuple[Artifact, ...]) -> int:
    """Copy media and common files; sync directory contents independently of editions."""
    result_dir = cfg.runtime.project_paths.result_dir
    deploy_dir = cfg.deploy_dir
    skipped = 0
    # Referring common metadata follows the other assets.
    for artifact in sorted(artifacts, key=lambda a: a.kind == ArtifactKind.COMMON_METADATA):
        kind, name = artifact.kind, artifact.name
        if kind not in _ANCILLARY_DIRS and kind not in _COMMON_DIRS:
            continue
        if c.NODEPLOY_FNAMEPART in name:
            ui.nodeploy_line(f"{name} not deployed due to filename")
            continue
        if kind in _COMMON_DIRS:
            source = Path(name)
            destination = deploy_dir / _COMMON_DIRS[kind]
        else:
            source_dir, destination_dir = _ANCILLARY_DIRS[kind]
            source = result_dir / source_dir / name
            destination = deploy_dir / destination_dir
            if kind in (ArtifactKind.MIDI, ArtifactKind.AUDIO):
                destination /= name

        if not source.exists():
            ui.warning_line(f"Could not access {source} for deployment")
            continue
        ensure_dir(destination)
        if source.is_dir():
            skipped += sync_tree(source, destination)
            ui.deploy_line(f"{destination.parent.name}/{destination.name}/")
            continue
        target = destination / source.name
        if _identical(source, target):
            skipped += 1
            continue
        shutil.copy2(source, target)
        ui.deploy_line(str(target.relative_to(deploy_dir) if target.is_relative_to(deploy_dir) else target))
    return skipped


def _report_editions(ui: UI, result: DeploymentResult) -> None:
    """Summarize strict deployment and distinguish retryable failures."""
    if not (result.installed or result.unchanged or result.excluded or result.rejected):
        return
    summary = (f"Edition deployment: {len(result.installed)} installed, "
               f"{len(result.unchanged)} unchanged, {len(result.excluded)} excluded, "
               f"{len(result.rejected)} rejected.")
    if not result.rejected:
        ui.info_line(summary)
        return
    ui.error_line(summary)
    ui.info_line("Run inventory kept.")
    if any(edition.retryable for edition in result.rejected):
        ui.info_line("If you can restore the exact artifacts from this run, retry with --deploy-last. "
                     "Otherwise, rebuild.")
    if any(not edition.retryable for edition in result.rejected):
        ui.info_line("Editions with missing or invalid inventory records require a rebuild.")


def deploy_results(ui: UI, cfg: Config, inventory: InventoryFile | None = None) -> DeploymentResult:
    """Deploy the selected inventory, or only configured assets in common mode.

    Strict preflight rejects editions individually; permissive preflight must
    validate every advertised package before any deployment writes. Each edition
    is installed with rollback, not multi-file atomic visibility to readers.
    Rejections and write exceptions keep the selected run inventory for retry.
    """
    result = DeploymentResult()
    if cfg.runtime.in_container:
        return result
    if cfg.deploy_common:
        # Common-only publication never edits or consumes the latest build inventory.
        inventory = None
    elif inventory is None or not inventory.path.is_file():
        ui.nodeploy_line("Nothing to deploy!")
        return DeploymentResult(blocked=True)

    if not cfg.deploy_dir.is_dir():
        ui.nodeploy_line(f"Results NOT copied to deploy directory. Directory not found: {cfg.deploy_dir}")
        if inventory is not None:
            ui.info_line("Run inventory kept. Restore the deploy directory, then run --deploy-last.")
        return DeploymentResult(blocked=True)

    common_settings = (
        (ArtifactKind.COMMON_ICON, cfg.common_deploy_icons),
        (ArtifactKind.COMMON_SOCIAL, cfg.common_deploy_social_images),
        (ArtifactKind.COMMON_METADATA, cfg.common_deploy_metadata),
        (ArtifactKind.COMMON_OTHER, cfg.common_deploy_other),
    )
    common = tuple(dict.fromkeys(Artifact(kind, str(name)) for kind, names in common_settings
                                 for name in sorted(names)))
    snapshot = inventory.add_common(inventory.read(), common) if inventory is not None else InventorySnapshot(common)
    artifacts = tuple(dict.fromkeys(snapshot.artifacts))
    for record in snapshot.records:
        if isinstance(record, UnrecognizedLine) and record.text.strip() and c.RESULTLIST_SEPARATOR not in record.text:
            ui.warning_line(f"Skipping deformed result list line: {record.text}")

    policy = _EditionPolicy(cfg.require_json_for_pdf_deploy, cfg.require_multikey_for_pdf_deploy)
    groups = _edition_groups(ui, artifacts, policy, result)
    receipts = snapshot.receipts(OrdinaryReceipt)
    companions = snapshot.receipts(CompanionReceipt)
    plans = []
    for group in sorted(groups.values(), key=lambda group: group.stem):
        if c.NODEPLOY_FNAMEPART in group.pdf_name:
            result.excluded.append(group.pdf_name)
            ui.nodeploy_line(f"{group.pdf_name} not deployed due to filename")
            continue
        try:
            plan = _plan_edition(ui, cfg, group, policy, receipts.get(group.pdf_name), companions.get(group.pdf_name))
        except (OSError, ValueError, TypeError, KeyError, RecursionError) as error:
            if not policy.strict:
                raise
            _reject(ui, result, group.pdf_name, error)
            continue
        if plan.files:
            plans.append(plan)

    skipped = 0
    if not policy.strict:
        # Preserve the legacy publication order of independent PDFs before packages.
        plans.sort(key=lambda plan: plan.index_destination is not None)
        # Publish supporting media before referring metadata. Ordinary JSON now
        # travels with its edition, so ancillary media precede the edition plans.
        skipped += _deploy_ancillary(ui, cfg, tuple(a for a in artifacts if a.kind != ArtifactKind.COMMON_METADATA))
        artifacts = tuple(a for a in artifacts if a.kind == ArtifactKind.COMMON_METADATA)
    skipped += sum(_install_edition(ui, cfg, plan, policy, result) for plan in plans)
    skipped += _deploy_ancillary(ui, cfg, artifacts)
    if skipped:
        ui.nodeploy_line(f"Skipped {skipped} existing identical file{'s' if skipped != 1 else ''} during deploy")
    if policy.strict:
        _report_editions(ui, result)
    if result.successful and inventory is not None:
        inventory.path.unlink()
    return result
