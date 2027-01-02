"""Shared YAML parsing for the CLI and example workflow runner."""

from __future__ import annotations

import yaml
from yaml.nodes import MappingNode

from .errors import ConfigurationError


class ConfigLoader(yaml.SafeLoader):
    """Reject repeated explicit mapping keys before expanding YAML merges."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._checked_mappings: set[MappingNode] = set()

    def flatten_mapping(self, node: MappingNode) -> None:
        if node not in self._checked_mappings:
            self._checked_mappings.add(node)
            keys: set[object] = set()
            for key_node, _ in node.value:
                # Merge keys are special YAML tags, not regular mapping keys.
                key = (
                    ("yaml-merge",)
                    if key_node.tag == "tag:yaml.org,2002:merge"
                    else self.construct_object(key_node)
                )
                if key in keys:
                    raise ConfigurationError("DUPLICATE_CONFIGURATION_KEY")
                keys.add(key)
        super().flatten_mapping(node)
