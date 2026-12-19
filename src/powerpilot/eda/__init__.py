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
from .diff import AttributeChange, ComponentDiff, NetDiff, ProjectDiffReport, diff_eprj3_projects
from .eprj3_editor import ComponentParamEdit, EditExecutionResult, edit_eprj3_copy
from .eprj3_reader import Component, iter_records, read_eprj3
from .model_mapping import (
    MappedComponent,
    MappingBlocker,
    MissingAttributeNotice,
    NodeVerificationReport,
    PinMapping,
    ResolvedParam,
    SchematicModelMap,
    build_spice_model_map,
    verify_key_nodes,
)
from .netlist_extractor import ExtractedNetlistResult, extract_buck_netlist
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
    "AttributeChange",
    "BuckTopologyReport",
    "CliProbeReport",
    "Component",
    "ComponentDiff",
    "ComponentParamEdit",
    "EditExecutionResult",
    "ExtractedNetlistResult",
    "FormatValidationResult",
    "LcedaHeadlessSession",
    "MappedComponent",
    "MappingBlocker",
    "MissingAttributeNotice",
    "NetDiff",
    "NetFlagInfo",
    "NodeVerificationReport",
    "ParsedEngineeringValue",
    "PinConnection",
    "PinMapping",
    "ProjectCopyResult",
    "ProjectDiffReport",
    "ProjectValidationReport",
    "ResolvedParam",
    "SchematicComponent",
    "SchematicGraph",
    "SchematicModelMap",
    "SchematicNet",
    "build_spice_model_map",
    "copy_eprj3_project",
    "diff_eprj3_projects",
    "edit_eprj3_copy",
    "extract_buck_netlist",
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
    "verify_key_nodes",
    "verify_project_hashes",
]
