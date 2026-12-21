from __future__ import annotations

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src.api import connection_routes
from src.trading.connections import ConnectionStore
from src.trading.credentials import CredentialStore


class _MemoryCredentials:
    def __init__(self):
        self.values: dict[tuple[str, str], str] = {}

    def get_password(self, service_name: str, username: str):
        return self.values.get((service_name, username))

    def set_password(self, service_name: str, username: str, password: str):
        self.values[(service_name, username)] = password

    def delete_password(self, service_name: str, username: str):
        self.values.pop((service_name, username), None)


@pytest.fixture
def deletion_client(tmp_path, monkeypatch):
    from src.portfolio.config import PortfolioSettingsStore

    credentials = _MemoryCredentials()
    store = ConnectionStore(tmp_path / "connections.json", credential_store=CredentialStore(credentials))
    store.create("main-alpaca", "alpaca-live-sdk-readonly", "Main Alpaca")
    store.credentials.save("main-alpaca", {"api_key": "test-key", "secret_key": "test-secret"})
    settings = PortfolioSettingsStore(tmp_path / "portfolio.json", connection_store=store)
    monkeypatch.setattr(connection_routes, "ConnectionStore", lambda: store)
    monkeypatch.setattr(connection_routes, "PortfolioSettingsStore", lambda: settings)
    app = FastAPI()
    connection_routes.register_connection_routes(app)
    return TestClient(app, raise_server_exceptions=False), store, settings, credentials


@pytest.mark.parametrize("enabled", [True, False])
def test_delete_rejects_portfolio_references_until_settings_are_saved(deletion_client, enabled):
    client, store, settings, credentials = deletion_client
    settings.save({"sources": [{"connection_id": "main-alpaca", "enabled": enabled}]})
    original_settings = settings.path.read_bytes()
    response = client.delete("/api/connections/main-alpaca")
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "connection_in_use"
    assert "remove this connection from the portfolio" in response.json()["detail"]["message"]
    assert store.get("main-alpaca").id == "main-alpaca"
    assert settings.path.read_bytes() == original_settings
    assert credentials.values

    settings.save({"sources": []})
    assert client.delete("/api/connections/main-alpaca").status_code == 200
    assert store.list() == []
    assert credentials.values == {}


@pytest.mark.parametrize("error_type", [RuntimeError, PermissionError])
def test_delete_returns_vault_failure_without_deleting_connection(deletion_client, monkeypatch, error_type):
    client, store, _, credentials = deletion_client

    def locked(*args):
        raise error_type("credential vault is locked")

    monkeypatch.setattr(credentials, "delete_password", locked)
    response = client.delete("/api/connections/main-alpaca")
    assert response.status_code == 503
    assert response.json()["detail"] == "credential vault is locked"
    assert store.get("main-alpaca").id == "main-alpaca"
    assert credentials.values


def test_connection_routes_create_list_and_check_without_returning_secrets(
    tmp_path,
    monkeypatch,
):
    store = ConnectionStore(
        tmp_path / "connections.json",
        credential_store=CredentialStore(_MemoryCredentials()),
    )
    monkeypatch.setattr(connection_routes, "ConnectionStore", lambda: store)
    monkeypatch.setattr(
        connection_routes,
        "check_connection",
        lambda profile_id, **kwargs: {
            "status": "ok",
            "profile_id": profile_id,
            "connection_id": kwargs["connection_id"],
        },
    )
    app = FastAPI()
    connection_routes.register_connection_routes(app)
    client = TestClient(app)

    created = client.post(
        "/api/connections",
        json={
            "id": "main-alpaca",
            "profile_id": "alpaca-live-sdk-readonly",
            "label": "Main Alpaca",
        },
    )
    assert created.status_code == 200
    saved = client.post(
        "/api/connections/main-alpaca/credentials",
        json={
            "values": {
                "api_key": "must-not-leak-key",
                "secret_key": "must-not-leak-secret",
            }
        },
    )
    assert saved.status_code == 200
    listed = client.get("/api/connections").json()
    assert listed["connections"][0]["id"] == "main-alpaca"
    assert listed["connections"][0]["portfolio_compatibility"]["level"] == "contract_tested"
    alpaca_profiles = [row for row in listed["profiles"] if row.get("connector") == "alpaca"]
    assert {row["portfolio_compatibility"]["level"] for row in alpaca_profiles} == {"contract_tested"}
    assert "must-not-leak" not in str(listed).lower()
    assert [field["name"] for field in listed["connections"][0]["credential_fields"]] == [
        "api_key",
        "secret_key",
    ]
    checked = client.post("/api/connections/main-alpaca/check")
    assert checked.json()["report"]["connection_id"] == "main-alpaca"


def test_connection_routes_reject_credentials_not_declared_by_profile(tmp_path, monkeypatch):
    store = ConnectionStore(
        tmp_path / "connections.json",
        credential_store=CredentialStore(_MemoryCredentials()),
    )
    store.create("main-alpaca", "alpaca-live-sdk-readonly", "Main Alpaca")
    monkeypatch.setattr(connection_routes, "ConnectionStore", lambda: store)
    app = FastAPI()
    connection_routes.register_connection_routes(app)
    client = TestClient(app)

    response = client.post(
        "/api/connections/main-alpaca/credentials",
        json={"values": {"withdrawal_token": "must-not-be-accepted"}},
    )
    assert response.status_code == 400


@pytest.fixture
def ibkr_endpoint_client(tmp_path, monkeypatch):
    from src.trading import connections
    from src.trading.connectors.ibkr import local
    from src.trading.connectors.futu import sdk as futu

    store = ConnectionStore(tmp_path / "connections.json", credential_store=CredentialStore(_MemoryCredentials()))
    store.create("ibkr-paper", "ibkr-paper-local", "Paper")
    store.create("ibkr-live", "ibkr-live-local-readonly", "Live")
    store.create("ibkr-mcp", "ibkr-live-official-mcp-readonly", "Remote")
    store.create("futu-paper", "futu-paper-sdk", "Futu Paper")
    store.create("futu-live", "futu-live-sdk-readonly", "Futu Live")
    monkeypatch.setattr(connection_routes, "ConnectionStore", lambda: store)
    monkeypatch.setattr(connections, "ConnectionStore", lambda: store)
    monkeypatch.setattr(local, "config_path", lambda: tmp_path / "ibkr-local.json")
    monkeypatch.setattr(futu, "config_path", lambda: tmp_path / "futu.json")
    monkeypatch.setattr(futu, "tcp_port_open", lambda *a, **k: pytest.fail("unexpected Futu access"))
    # Any accidental socket access is a test failure, including saving/listing.
    monkeypatch.setattr(local, "tcp_port_open", lambda *a, **k: pytest.fail("unexpected broker access"))
    app = FastAPI()
    connection_routes.register_connection_routes(app)
    return TestClient(app), store


def test_ibkr_endpoint_persists_per_connection_and_is_used_for_reads(ibkr_endpoint_client):
    from src.trading.service import _ibkr_config
    from src.trading.profiles import profile_by_id

    client, store = ibkr_endpoint_client
    defaults = {row["id"]: row for row in client.get("/api/connections").json()["connections"]}
    assert defaults["ibkr-paper"]["effective_endpoint"] == {"host": "127.0.0.1", "port": 7497}
    assert defaults["ibkr-live"]["effective_endpoint"] == {"host": "127.0.0.1", "port": 7496}
    response = client.put("/api/connections/ibkr-paper/endpoint", json={"host": " host.docker.internal ", "port": 4002})
    assert response.status_code == 200
    # Re-read the persisted file; the other connection stays on its defaults.
    assert store.get("ibkr-paper").endpoint == {"host": "host.docker.internal", "port": 4002}
    listed = {row["id"]: row for row in client.get("/api/connections").json()["connections"]}
    assert listed["ibkr-paper"]["effective_endpoint"] == {"host": "host.docker.internal", "port": 4002}
    assert listed["ibkr-live"]["effective_endpoint"] == {"host": "127.0.0.1", "port": 7496}
    assert "effective_endpoint" not in listed["ibkr-mcp"]
    cfg = _ibkr_config(profile_by_id("ibkr-paper-local"), {"connection_id": "ibkr-paper"})
    assert (cfg.host, cfg.port, cfg.profile, cfg.readonly) == ("host.docker.internal", 4002, "paper", True)
    override = _ibkr_config(profile_by_id("ibkr-paper-local"), {"connection_id": "ibkr-paper", "port": 7497})
    assert override.port == 7497
    # Existing callers without a connection id keep the original defaults.
    assert _ibkr_config(profile_by_id("ibkr-paper-local"), {}).port == 7497


@pytest.mark.parametrize("host", ["", "   ", "https://localhost", "localhost:4002", "host/path", "host name", "user@host", "a" * 254])
def test_ibkr_endpoint_rejects_invalid_host(ibkr_endpoint_client, host):
    client, store = ibkr_endpoint_client
    response = client.put("/api/connections/ibkr-paper/endpoint", json={"host": host, "port": 4002})
    assert response.status_code in {400, 422}
    assert store.get("ibkr-paper").endpoint is None


@pytest.mark.parametrize("port", [0, 65536, 1.5, True, "4002", None])
def test_ibkr_endpoint_rejects_invalid_port(ibkr_endpoint_client, port):
    client, store = ibkr_endpoint_client
    assert client.put("/api/connections/ibkr-paper/endpoint", json={"host": "localhost", "port": port}).status_code == 422
    assert store.get("ibkr-paper").endpoint is None


@pytest.mark.parametrize("host,port", [("::1", 1), ("192.168.1.10", 65535), ("gateway.local", 4002)])
def test_ibkr_endpoint_accepts_hosts_and_port_boundaries(ibkr_endpoint_client, host, port):
    client, store = ibkr_endpoint_client
    assert client.put("/api/connections/ibkr-paper/endpoint", json={"host": host, "port": port}).status_code == 200
    assert store.get("ibkr-paper").endpoint == {"host": host, "port": port}


def test_ibkr_endpoint_rejects_remote_profiles_and_extra_settings(ibkr_endpoint_client):
    client, _ = ibkr_endpoint_client
    assert client.put("/api/connections/ibkr-mcp/endpoint", json={"host": "localhost", "port": 4002}).status_code == 400
    assert client.put("/api/connections/missing/endpoint", json={"host": "localhost", "port": 4002}).status_code == 400
    assert client.put("/api/connections/ibkr-paper/endpoint", json={"host": "localhost", "port": 4002, "readonly": False}).status_code == 422


def test_ibkr_endpoint_requires_settings_write_auth(ibkr_endpoint_client, monkeypatch):
    from src.api import security

    client, store = ibkr_endpoint_client
    monkeypatch.setattr(security, "_configured_api_key", lambda: "test-settings-key")
    assert client.put("/api/connections/ibkr-paper/endpoint", json={"host": "localhost", "port": 4002}).status_code == 401
    assert store.get("ibkr-paper").endpoint is None


def test_ibkr_endpoint_preserves_legacy_configuration_until_overridden(ibkr_endpoint_client, tmp_path):
    from src.trading.connectors.ibkr import local
    from src.trading.profiles import profile_by_id
    from src.trading.service import _ibkr_config

    client, _ = ibkr_endpoint_client
    local.config_path().write_text('{"host":"legacy.local","port":4002,"profile":"paper","client_id":123}')
    listed = {row["id"]: row for row in client.get("/api/connections").json()["connections"]}
    assert listed["ibkr-paper"]["effective_endpoint"] == {"host": "legacy.local", "port": 4002}
    assert listed["ibkr-live"]["effective_endpoint"]["port"] == 7496
    assert client.put("/api/connections/ibkr-paper/endpoint", json={"host": "custom.local", "port": 7497}).status_code == 200
    config = _ibkr_config(profile_by_id("ibkr-paper-local"), {"connection_id": "ibkr-paper"})
    assert (config.host, config.port, config.client_id, config.readonly) == ("custom.local", 7497, 123, True)
    with pytest.raises(ValueError, match="profile does not match"):
        _ibkr_config(profile_by_id("ibkr-live-local-readonly"), {"connection_id": "ibkr-paper"})


def test_futu_endpoint_defaults_persistence_and_native_read_dispatch(ibkr_endpoint_client, monkeypatch):
    from src.trading import service
    from src.trading.connectors.futu import sdk as futu
    from src.trading.profiles import profile_by_id

    client, store = ibkr_endpoint_client
    listed = {row["id"]: row for row in client.get("/api/connections").json()["connections"]}
    for name in ("futu-paper", "futu-live"):
        assert listed[name]["effective_endpoint"] == {"host": "127.0.0.1", "port": 11111}
    assert client.put("/api/connections/futu-paper/endpoint", json={"host": "opend.local", "port": 11112}).status_code == 200
    assert store.get("futu-paper").endpoint == {"host": "opend.local", "port": 11112}
    listed = {row["id"]: row for row in client.get("/api/connections").json()["connections"]}
    assert listed["futu-paper"]["effective_endpoint"] == {"host": "opend.local", "port": 11112}
    assert listed["futu-live"]["effective_endpoint"] == {"host": "127.0.0.1", "port": 11111}
    assert listed["ibkr-paper"]["effective_endpoint"] == {"host": "127.0.0.1", "port": 7497}
    calls = []

    def read(config):
        calls.append((config.host, config.port, config.profile))
        return {"status": "ok"}

    monkeypatch.setattr(futu, "check_status", read)
    monkeypatch.setattr(futu, "get_account_snapshot", read)
    monkeypatch.setattr(futu, "get_positions", read)
    monkeypatch.setattr(futu, "get_quote", lambda symbol, *, config, **kwargs: read(config))
    assert client.post("/api/connections/futu-paper/check").status_code == 200
    service.get_account("futu-paper-sdk", connection_id="futu-paper")
    service.get_positions("futu-paper-sdk", connection_id="futu-paper")
    service.get_quote("AAPL", "futu-paper-sdk", connection_id="futu-paper")
    assert calls == [("opend.local", 11112, "paper")] * 4
    override = service._sdk_config(profile_by_id("futu-paper-sdk"), futu, {"connection_id": "futu-paper", "port": 11113})
    assert override.port == 11113


def test_futu_endpoint_keeps_legacy_gateway_settings_and_live_profile(ibkr_endpoint_client):
    from src.trading import service
    from src.trading.connectors.futu import sdk as futu
    from src.trading.profiles import profile_by_id

    client, _ = ibkr_endpoint_client
    futu.config_path().write_text('{"host":"legacy.local","port":11114,"filter_trdmarket":"US","acc_id":123}')
    listed = {row["id"]: row for row in client.get("/api/connections").json()["connections"]}
    assert listed["futu-live"]["effective_endpoint"] == {"host": "legacy.local", "port": 11114}
    assert client.put("/api/connections/futu-live/endpoint", json={"host": "opend.local", "port": 11115}).status_code == 200
    config = service._sdk_config(profile_by_id("futu-live-sdk-readonly"), futu, {"connection_id": "futu-live"})
    assert (config.host, config.port, config.profile, config.filter_trdmarket, config.acc_id) == ("opend.local", 11115, "live-readonly", "US", 123)
    assert service._sdk_config(profile_by_id("futu-live-sdk-readonly"), futu, {}).host == "legacy.local"


@pytest.mark.parametrize("connector,filename", [("ibkr", "ibkr-local.json"), ("futu", "futu.json")])
def test_connection_list_isolates_invalid_gateway_config(ibkr_endpoint_client, tmp_path, connector, filename):
    client, _ = ibkr_endpoint_client
    before = {row["id"]: row for row in client.get("/api/connections").json()["connections"]}
    (tmp_path / filename).write_text("{invalid json", encoding="utf-8")

    response = client.get("/api/connections")

    assert response.status_code == 200
    after = {row["id"]: row for row in response.json()["connections"]}
    assert after.keys() == before.keys()
    for connection_id, row in after.items():
        if row["connector"] == connector and row["transport"] != "remote_mcp":
            assert filename in row["endpoint_error"]
            assert "effective_endpoint" not in row
        else:
            assert row == before[connection_id]


@pytest.mark.parametrize("overrides,expected_port", [({}, 11112), ({"port": 11113}, 11113)])
def test_futu_tool_preserves_saved_endpoint_for_unsupplied_fields(ibkr_endpoint_client, monkeypatch, overrides, expected_port):
    from src.tools.trading_connector_tool import TradingCheckTool
    from src.trading.connectors.futu import sdk as futu

    client, _ = ibkr_endpoint_client
    assert client.put("/api/connections/futu-paper/endpoint", json={"host": "opend.local", "port": 11112}).status_code == 200
    calls = []

    def check(config):
        calls.append((config.host, config.port, config.profile))
        return {"status": "ok"}

    monkeypatch.setattr(futu, "check_status", check)
    result = json.loads(TradingCheckTool().execute(
        connection="futu-paper-sdk", connection_id="futu-paper", **overrides,
    ))

    assert result["status"] == "ok"
    assert calls == [("opend.local", expected_port, "paper")]
    if overrides:
        assert result["check_scope"] == "override"
        assert "connection_id" not in result
    else:
        assert result["connection_id"] == "futu-paper"


@pytest.mark.parametrize("name", ["ibkr-live", "futu-live"])
def test_gateway_file_change_during_verification(ibkr_endpoint_client, monkeypatch, capsys, name):
    from cli.commands.connectors import cmd_connector_check
    from src.tools.trading_connector_tool import TradingCheckTool
    from src.trading.connectors.futu import sdk
    from src.trading.connectors.ibkr import local

    client, store = ibkr_endpoint_client
    profile = store.get(name).profile_id
    module, method = (local, "check_local_status") if name == "ibkr-live" else (sdk, "check_status")
    path = module.config_path()

    def check(cfg):
        replacement = path.with_suffix(".new")
        replacement.write_text(json.dumps({"host": "private.local", "profile": "live-readonly" if module is local else "live"}))
        replacement.replace(path)
        return {"status": "ok", "connection_state": "connected"}

    monkeypatch.setattr(module, method, check)
    response = client.post(f"/api/connections/{name}/check")
    assert response.status_code == 409
    tool = json.loads(TradingCheckTool().execute(connection=profile, connection_id=name))
    assert tool["status"] == "error"
    assert cmd_connector_check(profile, connection_id=name) != 0
    output = capsys.readouterr().out
    for message in (response.text, tool["error"], output):
        assert "changed" in message and "private.local" not in message


@pytest.mark.parametrize("broker,field", [("tiger", "account")])
def test_named_reads_use_vault_without_empty_gateway_fields(ibkr_endpoint_client, monkeypatch, broker, field, capsys):
    from cli.commands import connectors
    from cli.commands.parser import build_parser
    from src.tools import trading_connector_tool as tools
    from src.trading import service
    from src.trading.connections import credential_fields

    client, store = ibkr_endpoint_client
    profile = f"{broker}-live-sdk-readonly"
    connection = store.create("desk", profile, "Desk")
    store.save_credentials(connection, {key: "fixture-" + key for key in credential_fields(profile)})
    sdk = service._sdk_module(broker)
    calls = []

    def read(config, **kwargs):
        calls.append(getattr(config, field))
        return {"status": "ok", "positions": [], "open_orders": [], "summary": []}

    for name in ("check_status", "get_positions", "get_account_snapshot", "get_open_orders"):
        monkeypatch.setattr(sdk, name, read)
    assert client.post("/api/connections/desk/check").json()["report"]["status"] == "ok"
    parser = build_parser()
    for tool, verb in (
        (tools.TradingCheckTool, "check"),
        (tools.TradingAccountTool, "account"),
        (tools.TradingPositionsTool, "positions"),
        (tools.TradingOrdersTool, "orders"),
    ):
        args = ["connector", verb, profile, "--connection-id", "desk"]
        assert json.loads(tool().execute(connection=profile, connection_id="desk"))["status"] == "ok"

        assert connectors._dispatch_connector(parser.parse_args(args)) == 0
        override = {field: 123}
        assert json.loads(tool().execute(connection=profile, connection_id="desk", **override))["status"] == "error"
        option = "--" + field.replace("_", "-")
        assert connectors._dispatch_connector(parser.parse_args([*args, option, "123"])) != 0
    assert calls == ["fixture-" + field] * 9



def test_connection_check_rejects_changes_during_read(ibkr_endpoint_client, monkeypatch):
    from dataclasses import replace
    from src.trading.connectors.futu import sdk

    client, store = ibkr_endpoint_client

    def check(config):
        row = store.get("futu-paper")
        store.save(replace(row, endpoint={"host": "changed.local", "port": 11112}))
        return {"status": "ok", "connection_state": "connected"}

    monkeypatch.setattr(sdk, "check_status", check)
    response = client.post("/api/connections/futu-paper/check")
    assert response.status_code == 409
    assert "changed.local" not in response.text



def test_duplicate_ids_isolated_before_vault_or_account_access(deletion_client, monkeypatch):
    from dataclasses import replace

    client, store, _, credentials = deletion_client
    original = store.get("main-alpaca")
    other = store.create("other", original.profile_id, "Other")
    store._write([original, other, replace(original, id=" MAIN-ALPACA ", label="Conflict")])
    before = store.path.read_bytes()
    secrets = credentials.values.copy()
    checked = []
    monkeypatch.setattr(store.credentials, "status", lambda key, fields: checked.append(key) or {})
    result = client.get("/api/connections").json()
    assert checked == ["other"]
    assert result["duplicate_ids"] == ["main-alpaca"]
    assert [row["id"] for row in result["connections"]] == ["other"]
    assert store.get(" OTHER ") == other
    for action in (
        lambda: store.get(original.id),
        lambda: store.ensure(original.id, original.profile_id, original.label),
        lambda: store.save(original),
        lambda: store.save_credentials(original, {"api_key": "replacement"}),
        lambda: store.select_account(original.id, "test"),
    ):
        with pytest.raises(ValueError, match="duplicate connection ID"):
            action()
    assert client.delete("/api/connections/main-alpaca").status_code == 400
    assert store.path.read_bytes() == before
    assert credentials.values == secrets


@pytest.mark.parametrize("invalid", [{}, [], {"connections": None}])
def test_invalid_registry_is_not_replaced(deletion_client, invalid):
    client, store, _, _ = deletion_client
    store.path.write_text(json.dumps(invalid))
    assert client.get("/api/connections").status_code == 422
    with pytest.raises(ValueError, match="connections must be a list"):
        store.ensure("other", "alpaca-live-sdk-readonly", "Other")
    assert json.loads(store.path.read_text()) == invalid


def test_selected_duplicate_blocks_portfolio_reads_and_refresh(deletion_client, monkeypatch):
    from src.api import portfolio_routes
    from src.portfolio.service import PortfolioService

    _, store, settings, _ = deletion_client
    settings.save({"sources": [{"connection_id": "main-alpaca"}]})
    row = store.get("main-alpaca")
    store._write([row, row])
    app = FastAPI()
    monkeypatch.setattr(portfolio_routes, "PortfolioService", lambda **kwargs: PortfolioService(
        settings_store=settings, get_account=lambda *_: pytest.fail("read ambiguous account"), **kwargs,
    ))
    portfolio_routes.register_portfolio_routes(app)
    with TestClient(app) as client:
        for method, suffix in [("GET", "/settings"), ("GET", "/history"), ("POST", "/refresh")]:
            response = client.request(method, "/api/portfolio" + suffix)
            assert response.status_code == 422
            assert response.json()["detail"]["code"] == "duplicate_connection_id"


@pytest.mark.parametrize("name,selected,returned,valid", [
    ("ibkr-live", "U718", ["U718"], True),
    ("ibkr-paper", "DU718", ["DU718"], True),
    ("ibkr-live", "U718", ["DU718"], False),
    ("ibkr-paper", "DU718", ["U718"], False),
    ("ibkr-live", "U718", ["U719"], False),
    ("ibkr-live", "U718", ["U718", "U719"], False),
    ("ibkr-live", "U718", [], False),
    ("ibkr-live", "U718", None, False),
])
def test_ibkr_check_requires_one_matching_account(
    ibkr_endpoint_client, monkeypatch, capsys, name, selected, returned, valid,
):
    from cli.commands.connectors import cmd_connector_check
    from src.tools.trading_connector_tool import TradingCheckTool
    from src.trading.connectors.ibkr import local

    client, store = ibkr_endpoint_client
    profile = store.select_account(name, selected).profile_id
    monkeypatch.setattr(local, "tcp_port_open", lambda *a, **k: True)
    monkeypatch.setattr(local, "ib_async_available", lambda: True)

    def read(config):
        assert config.account == selected
        return dict(status="ok", profile=config.profile, account=selected, accounts=returned)

    monkeypatch.setattr(local, "get_account_snapshot", read)
    api = client.post(f"/api/connections/{name}/check").json()["report"]
    tool = json.loads(TradingCheckTool().execute(connection_id=name))
    for report in (api, tool):
        assert report["connection_state"] == ("account_checked" if valid else "error")
        assert report["order_access_verified"] is False
        assert "U718" not in json.dumps(report) and "U719" not in json.dumps(report)
    assert (cmd_connector_check(profile, connection_id=name) == 0) is valid
    assert "U718" not in capsys.readouterr().out


@pytest.mark.parametrize("profile_id,marker,correct,wrong", [
    ("tiger-paper-sdk", "is_paper", True, False),
    ("futu-live-sdk-readonly", "trd_env", "REAL", "SIMULATE"),
    ("alpaca-live-sdk-readonly", "profile", "live-readonly", "live"),
])
def test_diagnostics_reject_conflicting_environment_markers(profile_id, marker, correct, wrong):
    from src.trading.profiles import profile_by_id
    from src.trading.verification import diagnostic_summary

    profile = profile_by_id(profile_id)
    report = dict(status="ok", profile_id=profile_id, connection_state="account_checked", account={marker: correct})
    assert diagnostic_summary(profile, report)["status"] == "ok"
    for change in (dict(account={marker: wrong}), dict(transport="remote_mcp"),
                   dict(connector="other"), dict(environment="unknown"), dict(error_code="authentication_failed")):
        result = diagnostic_summary(profile, {**report, **change})
        assert result["status"] == "error" and result["connection_state"] == "error"


@pytest.mark.parametrize("field,value", [
    ("profile_id", "private-diagnostic-value"), ("environment", "live"),
    ("connector", "other"), ("transport", "remote_mcp"),
    ("error_code", "private-diagnostic-value"), ("error", "private-diagnostic-value"),
    ("connection_state", "private-diagnostic-value"), ("sdk_installed", "true"),
    ("sdk", {"installed": False}), ("configured", "yes"),
    ("read_verified", False), ("read_verified", "true"),
    ("connection_state", "positions_checked"), ("connection_state", "sandbox_positions_checked"),
    ("account", None), ("account", {}), ("account", {"status": "error"}),
    ("account", {"error_code": "private-diagnostic-value"}),
    ("success", False), ("ok", False), ("complete", False), ("errors", ["private-diagnostic-value"]),
    ("partial", True), ("truncated", True), ("has_more", True), ("next_cursor", "private-diagnostic-value"),
    ("account", {"success": False}), ("account", {"complete": False}),
    ("account", {"errors": ["private-diagnostic-value"]}), ("account", {"partial": True}),
    ("account", {"truncated": True}), ("account", {"has_more": True}),
    ("account", {"next_cursor": "private-diagnostic-value"}), ("account", {"read_verified": False}),
])
@pytest.mark.parametrize("state", ["account_checked", "connected"])
def test_contradictory_check_cannot_claim_account_access(ibkr_endpoint_client, monkeypatch, capsys, field, value, state):
    from cli.commands import common, connectors
    from src.tools.trading_connector_tool import TradingCheckTool
    from src.trading.connectors.futu import sdk

    client, _ = ibkr_endpoint_client
    report = {"status": "ok", "connection_state": state, "sdk_installed": True,
              "account": {"trd_env": "SIMULATE"}, "read_verified": True, field: value}
    monkeypatch.setattr(sdk, "check_status", lambda cfg: report)
    api = client.post("/api/connections/futu-paper/check").json()["report"]
    agent = json.loads(TradingCheckTool().execute(connection="futu-paper-sdk", connection_id="futu-paper"))
    rc = connectors.cmd_connector_check("futu-paper-sdk", connection_id="futu-paper")
    out = capsys.readouterr().out
    assert "private-diagnostic-value" not in str((api, agent, out))
    assert rc == common.EXIT_RUN_FAILED and "read succeeded" not in out.lower()
    for result in (api, agent):
        assert result["status"] == result["connection_state"] == "error"
        assert result["order_access_verified"] is False


@pytest.mark.parametrize("operation,adapter,key", [
    ("get_account", "get_account_snapshot", "account"),
    ("get_positions", "get_positions", "positions"),
    ("get_open_orders", "get_open_orders", "open_orders"),
])
def test_account_reads_discard_conflicting_response(ibkr_endpoint_client, monkeypatch, operation, adapter, key):
    from src.trading import service
    from src.trading.connectors.futu import sdk

    profile = "futu-paper-sdk"
    private = {"acc_id": "other-account"}
    reply = {"status": "ok", "profile_id": profile, "environment": "paper",
             key: private if key == "account" else [private]}
    monkeypatch.setattr(sdk, adapter, lambda cfg, **kwargs: reply)
    read = getattr(service, operation)
    assert read(profile, connection_id="futu-paper")[key] == reply[key]
    for field, value in (("environment", "live"), ("profile_id", "futu-live-sdk-readonly"),
                         ("trd_env", "REAL"), ("config", {"is_paper": False})):
        reply[field] = value
        rejected = read(profile, connection_id="futu-paper")
        assert rejected["status"] == "error" and rejected["profile_id"] == profile
        assert key not in rejected and "other-account" not in json.dumps(rejected)
        del reply[field]
    for conflict in ({"config": {"trd_env": "REAL"}}, {"success": False}, {"partial": True},
                     {"complete": 1}, {"errors": ["private"]}, {"next_cursor": "private"},
                     {"environment": "live"}, {"account": {"profile_id": "other"}}):
        row = {**private, **conflict}
        reply[key] = row if key == "account" else [private, row]
        rejected = read(profile, connection_id="futu-paper")
        assert rejected["status"] == "error" and key not in rejected, conflict
        assert "other-account" not in json.dumps(rejected)
    reply[key] = private if key == "account" else [private]
    reply.update(complete=True, has_more=False, next_cursor=None, errors=[])
    assert read(profile, connection_id="futu-paper")["status"] == "ok"
    reply["has_more"] = True
    assert read(profile, connection_id="futu-paper")["status"] == "error"
    reply.update(has_more=False, acc_id=42)
    assert read(profile, connection_id="futu-paper")["status"] == "error"
    private.update(acc_id=42)
    assert read(profile, connection_id="futu-paper")["status"] == "ok"


def test_interrupted_rotation_requires_all_required_fields_before_recovery(deletion_client, monkeypatch):
    client, store, _, backend = deletion_client
    path = "/api/connections/main-alpaca/credentials"
    original = store.get("main-alpaca")

    def interrupted(*args):
        if args[1].endswith(":secret_key"):
            raise RuntimeError("private backend detail")
        write(*args)

    write = backend.set_password
    with monkeypatch.context() as failure:
        failure.setattr(backend, "set_password", interrupted)
        response = client.post(path, json={"values": {"api_key": "new-key", "secret_key": "new-secret"}})
    assert response.status_code == 503 and "private backend detail" not in response.text
    pending = store.get(original.id)
    assert pending.credentials_pending
    mixed = dict(backend.values)
    for values in ({"api_key": "other-key"}, {"api_key": "other-key", "secret_key": " "}, {}):
        rejected = client.post(path, json={"values": values})
        assert rejected.status_code == 400
        assert "new-key" not in rejected.text and "other-key" not in rejected.text
        assert store.get(original.id).binding_key == pending.binding_key and backend.values == mixed
    public = client.get("/api/connections").json()["connections"][0]
    assert not public["credentials_configured"] and not any(public["credential_status"].values())
    assert client.post(path, json={"values": {"api_key": "final-key", "secret_key": "final-secret"}}).status_code == 200
    saved = store.get(original.id)
    assert saved.vault_bound and saved.binding_key not in (original.binding_key, pending.binding_key)
    assert client.post(path, json={"values": {"secret_key": "rotated"}}).status_code == 200
    assert store.credentials.load(original.id, ("api_key", "secret_key")) == {"api_key": "final-key", "secret_key": "rotated"}


@pytest.mark.parametrize("field", ["enabled", "include_cash"])
@pytest.mark.parametrize("invalid", ["false", "true", 0, 1, None, [], {}])
def test_portfolio_scope_requires_json_booleans(tmp_path, monkeypatch, field, invalid):
    from src.api import portfolio_routes
    from src.portfolio.config import PortfolioSettingsStore
    from src.portfolio.service import PortfolioService

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    settings.connection_store.create("demo", "alpaca-live-sdk-readonly", "Demo")
    source = dict(connection_id="demo", label="Demo", enabled=False, include_cash=False)
    settings.save({"sources": [source]})
    original = settings.path.read_bytes()
    bad = {"sources": [{**source, field: invalid}]}
    app = FastAPI()
    portfolio_routes.register_portfolio_routes(app)
    client = TestClient(app)
    assert client.put("/api/portfolio/settings", json=bad).status_code == 422
    with pytest.raises(ValueError, match=field):
        settings.save(bad)
    assert settings.path.read_bytes() == original
    settings.path.write_text(json.dumps(bad))
    monkeypatch.setattr(PortfolioService, "_rates", lambda *_: pytest.fail("started refresh"))
    for method, suffix in [("GET", "/settings"), ("GET", "/history"), ("POST", "/refresh")]:
        response = client.request(method, "/api/portfolio" + suffix)
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "invalid_portfolio_scope"
    assert json.loads(settings.path.read_text()) == bad
    assert client.put("/api/portfolio/settings", json={"sources": [source]}).is_success
    assert settings.path.read_bytes() == original


def test_invalid_selection_cannot_create_a_legacy_connection(tmp_path, monkeypatch):
    from src.portfolio.config import PortfolioSettingsStore

    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    settings = PortfolioSettingsStore()
    with pytest.raises(ValueError, match="enabled"):
        settings.save({"sources": [
            {"connection_id": "legacy", "profile_id": "ibkr-paper-local"},
            {"connection_id": "file", "source_kind": "extraetf", "enabled": "false"},
        ]})
    assert settings.connection_store.list() == []
