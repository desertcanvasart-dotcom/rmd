from __future__ import annotations

from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from app import server
from app.server import app
from app.storage import WorkspaceStore


def approved_snapshot(store: WorkspaceStore, owner_id: str = "local") -> dict:
    snapshot = store.create_executive_snapshot(
        "snapshot-one", owner_id, "Board-ready July pack", {
            "title": "Executive synthesis",
            "summary": "Revenue is growing, but supplier costs are compressing margin.",
            "readiness": {
                "completed_analyses": 2, "total_analyses": 3,
                "coverage_percent": 67,
            },
            "constraint": {
                "primary": "margin", "title": "Supplier cost pressure",
                "rationale": "Supplier costs grew faster than revenue.",
                "classification": "operational",
            },
            "cards": [
                {"label": "Revenue", "value": 1_250_000, "format": "currency"},
                {"label": "Gross margin", "value": 31.4, "format": "percent"},
            ],
            "findings": [{
                "severity": "high", "title": "Margin compression",
                "evidence": "Gross margin declined 2.1 points.",
                "recommended_action": "Renegotiate the largest supplier contracts.",
            }],
            "source_filename": "private-board-source.xlsx",
        },
    )
    store.transition_executive_snapshot_review(
        snapshot["id"], owner_id, owner_id, "draft", "in_review", "Ready for review.",
    )
    return store.transition_executive_snapshot_review(
        snapshot["id"], owner_id, owner_id, "in_review", "approved", "Approved.",
    )


def portal_update(portal: dict, **overrides) -> dict:
    payload = {
        "name": portal["name"], "slug": portal["slug"],
        "brand_name": portal["brand_name"], "tagline": portal["tagline"],
        "primary_color": portal["primary_color"],
        "accent_color": portal["accent_color"],
        "support_email": "support@agency.example", "custom_domain": "",
        "access_mode": "private", "status": "draft",
        "allowed_origins_json": '["https://agency.example"]',
    }
    payload.update(overrides)
    return payload


def test_private_and_public_portal_lifecycle(tmp_path: Path, monkeypatch):
    store = WorkspaceStore(tmp_path / "data", "portal-test-key")
    monkeypatch.setattr(server, "workspace_store", store)
    client = TestClient(app)
    snapshot = approved_snapshot(store)

    created = client.post("/api/portals", data={
        "name": "Client insights", "slug": "north-star",
        "brand_name": "North Star Travel", "tagline": "Decisions you can defend",
    })
    assert created.status_code == 200
    portal = created.json()
    assert portal["status"] == "draft"
    assert portal["publications"] == []

    duplicate = client.post("/api/portals", data={
        "name": "Duplicate", "slug": "north-star",
        "brand_name": "Another Agency",
    })
    assert duplicate.status_code == 409

    premature = client.post(
        f'/api/portals/{portal["id"]}',
        data=portal_update(portal, status="published"),
    )
    assert premature.status_code == 409

    publication = client.post(
        f'/api/portals/{portal["id"]}/publications',
        data={
            "resource_type": "executive_snapshot", "resource_id": snapshot["id"],
            "title": "July management view",
        },
    )
    assert publication.status_code == 200
    publication_id = publication.json()["publication"]["id"]

    published = client.post(
        f'/api/portals/{portal["id"]}',
        data=portal_update(portal, status="published"),
    )
    assert published.status_code == 200
    assert published.json()["active_link_count"] == 0
    assert client.get("/portal/north-star").status_code == 404

    first_link = client.post(
        f'/api/portals/{portal["id"]}/access-links',
        data={"label": "Client CFO", "expires_in_days": 7, "max_views": 2},
    )
    assert first_link.status_code == 200
    secure_path = first_link.json()["url_path"]
    assert first_link.json()["embed_url_path"].startswith("/embed/north-star/access/")
    assert "token_hash" not in first_link.text
    for expected_count in (1, 2):
        view = client.get(secure_path)
        assert view.status_code == 200
        assert "North Star Travel" in view.text
        assert "$1,250,000" in view.text
        assert "private-board-source.xlsx" not in view.text
        assert view.headers["cache-control"].startswith("private, no-store")
        assert view.headers["x-frame-options"] == "DENY"
        detail = client.get(f'/api/portals/{portal["id"]}').json()
        assert detail["access_links"][0]["view_count"] == expected_count
    assert client.get(secure_path).status_code == 404

    revoked_link = client.post(
        f'/api/portals/{portal["id"]}/access-links',
        data={"label": "Reviewer", "expires_in_days": 3, "max_views": 4},
    ).json()
    link_id = revoked_link["link"]["id"]
    assert client.post(
        f'/api/portals/{portal["id"]}/access-links/{link_id}/revoke'
    ).status_code == 200
    assert client.get(revoked_link["url_path"]).status_code == 404

    embed_link = client.post(
        f'/api/portals/{portal["id"]}/access-links',
        data={"label": "Embedded view", "expires_in_days": 3, "max_views": 1},
    ).json()["embed_url_path"]
    denied_embed = client.get(embed_link, headers={"referer": "https://wrong.example/page"})
    assert denied_embed.status_code == 403
    allowed_embed = client.get(
        embed_link, headers={"referer": "https://agency.example/client/report"},
    )
    assert allowed_embed.status_code == 200
    assert "embedded" in allowed_embed.text
    assert "x-frame-options" not in allowed_embed.headers
    assert "frame-ancestors https://agency.example" in allowed_embed.headers["content-security-policy"]
    assert client.get(embed_link, headers={"referer": "https://agency.example"}).status_code == 404

    public = client.post(
        f'/api/portals/{portal["id"]}',
        data=portal_update(portal, status="published", access_mode="public"),
    )
    assert public.status_code == 200
    assert public.json()["public_path"] == "/portal/north-star"
    assert client.get("/portal/north-star").status_code == 200
    embed_config = client.get(f'/api/portals/{portal["id"]}/embed')
    assert embed_config.status_code == 200
    assert embed_config.json()["url_path"] == "/embed/north-star"
    assert "<iframe" in embed_config.json()["iframe_html"]
    public_embed = client.get(
        "/embed/north-star", headers={"origin": "https://agency.example"},
    )
    assert public_embed.status_code == 200
    assert "x-frame-options" not in public_embed.headers
    assert client.get(
        "/embed/north-star", headers={"origin": "https://not-allowed.example"},
    ).status_code == 403

    removed = client.delete(
        f'/api/portals/{portal["id"]}/publications/{publication_id}'
    )
    assert removed.status_code == 200
    assert client.get(f'/api/portals/{portal["id"]}').json()["status"] == "draft"
    assert client.get("/portal/north-star").status_code == 404
    assert client.delete(f'/api/portals/{portal["id"]}').json()["deleted"] is True


def test_portal_logo_is_sanitized_and_owner_scoped(tmp_path: Path, monkeypatch):
    store = WorkspaceStore(tmp_path / "data", "portal-test-key")
    monkeypatch.setattr(server, "workspace_store", store)
    client = TestClient(app)
    portal = client.post("/api/portals", data={
        "name": "Agency portal", "slug": "agency-portal",
        "brand_name": "Agency One",
    }).json()

    invalid = client.post(
        f'/api/portals/{portal["id"]}/logo',
        files={"file": ("logo.svg", b"<svg></svg>", "image/svg+xml")},
    )
    assert invalid.status_code == 400

    image = Image.new("RGB", (32, 24), "#c85a35")
    content = BytesIO()
    image.save(content, format="JPEG")
    uploaded = client.post(
        f'/api/portals/{portal["id"]}/logo',
        files={"file": ("logo.jpg", content.getvalue(), "image/jpeg")},
    )
    assert uploaded.status_code == 200
    logo = client.get(f'/api/portals/{portal["id"]}/logo')
    assert logo.status_code == 200
    assert logo.headers["content-type"] == "image/png"
    assert logo.content.startswith(b"\x89PNG")

    other = store.create_white_label_portal(
        "other-portal", "other-owner", "Other", "other-agency", "Other Agency", "",
    )
    assert other
    listed = client.get("/api/portals").json()["portals"]
    assert [item["id"] for item in listed] == [portal["id"]]
    assert client.get("/api/portals/other-portal").status_code == 404


def test_custom_domain_routes_only_published_portal(tmp_path: Path, monkeypatch):
    store = WorkspaceStore(tmp_path / "data", "portal-test-key")
    monkeypatch.setattr(server, "workspace_store", store)
    client = TestClient(app)
    snapshot = approved_snapshot(store)
    portal = client.post("/api/portals", data={
        "name": "Branded client portal", "slug": "branded-client",
        "brand_name": "Horizon Journeys",
    }).json()
    assert client.post(
        f'/api/portals/{portal["id"]}/publications', data={
            "resource_type": "executive_snapshot", "resource_id": snapshot["id"],
            "title": "Management overview",
        },
    ).status_code == 200
    update = portal_update(
        portal, status="published", access_mode="public",
        custom_domain="insights.horizon.example",
    )
    assert client.post(f'/api/portals/{portal["id"]}', data=update).status_code == 200

    branded = client.get("/", headers={"host": "insights.horizon.example"})
    assert branded.status_code == 200
    assert "Horizon Journeys" in branded.text
    assert client.get("/", headers={"host": "testserver"}).status_code == 200

    draft_update = dict(update, status="draft")
    assert client.post(f'/api/portals/{portal["id"]}', data=draft_update).status_code == 200
    assert client.get("/", headers={"host": "insights.horizon.example"}).status_code == 404
