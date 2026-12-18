"""Shared pytest fixtures for isolated filesystem testing."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture()
def fake_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


@pytest.fixture()
def fake_project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    return project
