"""Tests for the question mark tooltips: every setting and every table column has one."""

import re

import pytest
from fastapi.testclient import TestClient

from etal.app import create_app
from etal.config import Config
from etal.settings import Settings, save_settings
from etal.storage import Storage
from etal.web.settings_form import FIELDS, Rows, hidden_fields
from etal.web.ui import tip

# Columns whose name says all there is to it.
OBVIOUS_COLUMNS = {"Title"}
TABLE_PAGES = ("/reports", "/agents", "/assignments", "/settings/revisions")


@pytest.fixture
def client(tmp_path):
    """A client on a data directory with a report by an agent, an assignment and a revision."""
    with Storage(tmp_path) as storage:
        agent = storage.create_agent(
            type="independent", harness="fake", model="mocked", cost_budget_usd=1, time_budget_s=60
        )
        folder = storage.workspace_dir(agent.id) / "report"
        folder.mkdir()
        (folder / "report.md").write_text("# Warmup helps\n")
        storage.store_report(
            folder,
            report_id=f"independent-{agent.id}",
            type="independent",
            title="Warmup helps",
            abstract="Abstract.",
            agent_id=agent.id,
        )
        storage.create_assignment(instruction="Check it.", probability=0.5)
        save_settings(storage, Settings(goal="Train faster."))
    app = create_app(Config(data_dir=tmp_path, gpus_mb=(16384,)), tick_s=3600)
    with TestClient(app) as client:
        yield client


def headers(page):
    """Each table header cell of a page as (its text without the tooltip, has a tooltip)."""
    cells = []
    for inner in re.findall(r"<th[^>]*>(.*?)</th>", page, re.S):
        text = re.sub(r'<span class="pop tip-text".*?</span>|<[^>]+>', "", inner).strip()
        cells.append((text, 'class="tip"' in inner))
    return cells


def test_tip_names_its_label_and_describes_it_with_escaped_text():
    html = tip("Cost", "At <list> price.", "cost")
    assert '<button type="button" class="tip" id="tip-cost" aria-label="About Cost"' in html
    assert 'aria-describedby="tip-cost-text"' in html
    assert 'id="tip-cost-text" role="tooltip" popover="manual">At &lt;list&gt; price.' in html
    assert tip("A", "b") == tip("A", "b") != tip("A", "c")


def test_every_setting_has_a_tooltip(client):
    for field in FIELDS:
        assert field.hint, field.name
        if isinstance(field, Rows):
            assert all(field.hints.get(part) for part in field.parts), field.name

    page = client.get("/settings").text
    for field in FIELDS:
        if field.name not in hidden_fields(real_gpu=True):
            assert f'id="tip-{field.name}"' in page, field.name
    for part in ("name", "weight", "reports", "min_reports", "instruction"):
        assert f'id="tip-agent_types.0.{part}"' in page
        assert f'id="tip-agent_types.__n__.{part}"' in page  # in the template of a new card
    for key in ("models.0", "models.__n__", "checker_model", "overview_model"):
        for part in ("harness", "model", "effort", "subagent_model", "subagent_effort"):
            assert f'id="tip-{key}.{part}"' in page


@pytest.mark.parametrize("path", (*TABLE_PAGES, "/settings"))
def test_tooltip_ids_are_unique_and_every_column_has_a_tooltip(client, path):
    page = client.get(path).text
    cells = [(text, has_tip) for text, has_tip in headers(page) if text]
    if path in TABLE_PAGES:
        assert cells, "the page shows no table"
    assert [text for text, has_tip in cells if not has_tip and text not in OBVIOUS_COLUMNS] == []
    ids = re.findall(r'class="tip" id="([^"]+)"', page)
    assert len(ids) == len(set(ids))
