from fastapi.testclient import TestClient
from app.main import app, Base, engine

client = TestClient(app)

def setup_function():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

def register(team, email):
    return client.post('/api/auth/register', json={
        'team_name': team, 'email': email, 'password': 'strong-password-123'
    })

def auth(token):
    return {'Authorization': f'Bearer {token}'}

def test_register_login_and_team_scoped_fleet():
    r = register('Ocean Team A', 'admin-a@example.com')
    assert r.status_code == 200
    token_a = r.json()['access_token']
    assert client.get('/api/me', headers=auth(token_a)).status_code == 200

    add = client.post('/api/fleet', headers=auth(token_a), json={
        'mmsi': '440123456', 'name': 'TEST VESSEL', 'lat': 35.1, 'lon': 129.1,
        'sog': 10, 'cog': 90
    })
    assert add.status_code == 200
    assert len(client.get('/api/fleet', headers=auth(token_a)).json()) == 1

    r2 = register('Ocean Team B', 'admin-b@example.com')
    token_b = r2.json()['access_token']
    assert client.get('/api/fleet', headers=auth(token_b)).json() == []

def test_admin_can_create_member_and_member_can_login():
    r = register('Crew Team', 'owner@example.com')
    token = r.json()['access_token']
    created = client.post('/api/team/members', headers=auth(token), json={
        'email': 'crew@example.com', 'password': 'member-password-123'
    })
    assert created.status_code == 200
    login = client.post('/api/auth/login', json={
        'email': 'crew@example.com', 'password': 'member-password-123'
    })
    assert login.status_code == 200
    assert login.json()['user']['role'] == 'member'

def test_provider_status_never_claims_live_data_in_demo_mode():
    r = register('Demo Team', 'demo@example.com')
    token = r.json()['access_token']
    status = client.get('/api/provider/status', headers=auth(token)).json()
    assert status['ready'] is False
    assert status['live_positions'] is False

def test_ais_ingest_requires_configured_secret(monkeypatch):
    import app.main as main
    monkeypatch.setattr(main, 'AIS_INGEST_TOKEN', 'unit-test-ingest-secret')
    denied = client.post('/api/ingest/ais', json={'items':[{'mmsi':'440999999','name':'INGEST TEST','lat':35.0,'lon':129.0}]})
    assert denied.status_code == 401
    accepted = client.post('/api/ingest/ais', headers={'X-Ingest-Token':'unit-test-ingest-secret'}, json={'items':[{'mmsi':'440999999','name':'INGEST TEST','lat':35.0,'lon':129.0,'sog':5.2}]})
    assert accepted.status_code == 200
    assert accepted.json()['accepted'] == 1
