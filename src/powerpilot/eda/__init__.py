"""Folder project reader and JLCEDA Pro integration."""

from .cli_bridge import (
    CliProbeReport,
    FormatValidationResult,
    LcedaHeadlessSession,
    ProjectCopyResult,
    ProjectValidationReport,
    copy_eprj3_project,
    find_lceda_pro,
    probe_cli_capabilities,
    snapshot_project_hashes,
    validate_eprj3_file,
    validate_eprj3_project,
    verify_project_hashes,
)
from .eprj3_reader import Component, iter_records, read_eprj3
from .schematic import (
    NetFlagInfo,
    PinConnection,
    SchematicComponent,
    SchematicGraph,
    SchematicNet,
    read_schematic,
)
from .topology import BuckTopologyReport, identify_buck_topology
from .units import ParsedEngineeringValue, parse_engineering_value

__all__ = [
    "BuckTopologyReport",
    "CliProbeReport",
    "Component",
    "FormatValidationResult",
    "LcedaHeadlessSession",
    "NetFlagInfo",
    "ParsedEngineeringValue",
    "PinConnection",
    "ProjectCopyResult",
    "ProjectValidationReport",
    "SchematicComponent",
    "SchematicGraph",
    "SchematicNet",
    "copy_eprj3_project",
    "find_lceda_pro",
    "identify_buck_topology",
    "iter_records",
    "parse_engineering_value",
    "probe_cli_capabilities",
    "read_eprj3",
    "read_schematic",
    "snapshot_project_hashes",
    "validate_eprj3_file",
    "validate_eprj3_project",
    "verify_project_hashes",
]
