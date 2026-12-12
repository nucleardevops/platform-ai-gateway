"""The sources file: which documents are indexed and which EntraID app roles may read them.

Access is deny-by-default: a Git document that matches no access rule is not indexed.
"""

from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class GitAccessRule(BaseModel):
    """Documents under path_prefix (relative to the synced docs root) are readable by allowed_roles."""

    path_prefix: str
    allowed_roles: list[str] = Field(min_length=1)


class GitSourceConfig(BaseModel):
    """Markdown files from a Git repository, synced to S3 by that repository's CI."""

    enabled: bool = True
    s3_prefix: str
    web_url_base: str
    access_rules: list[GitAccessRule] = Field(min_length=1)

    def roles_for(self, relative_path: str) -> list[str] | None:
        """Return the roles of the most specific matching rule, or None when no rule matches."""
        matching = [rule for rule in self.access_rules if relative_path.startswith(rule.path_prefix)]
        if not matching:
            return None
        most_specific = max(matching, key=lambda rule: len(rule.path_prefix))
        return most_specific.allowed_roles


class ConfluenceSpaceConfig(BaseModel):
    """One Confluence space. Every page in it must be readable by all users holding allowed_roles."""

    space_key: str
    allowed_roles: list[str] = Field(min_length=1)
    exclude_labels: list[str] = Field(default_factory=list)


class ConfluenceSourceConfig(BaseModel):
    """Pages from Confluence spaces, read with a service account."""

    enabled: bool = False
    spaces: list[ConfluenceSpaceConfig] = Field(default_factory=list)


class SourcesConfig(BaseModel):
    """All document sources of the ingestion job."""

    git: GitSourceConfig | None = None
    confluence: ConfluenceSourceConfig = Field(default_factory=ConfluenceSourceConfig)

    @classmethod
    def load(cls, path: Path) -> "SourcesConfig":
        """Read and validate the sources YAML file."""
        with path.open(encoding="utf-8") as file:
            raw = yaml.safe_load(file)
        return cls.model_validate(raw)
