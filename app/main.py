from __future__ import annotations
import os, math, re, hmac
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from fastapi import FastAPI, Depends, HTTPException, status, Query, Header
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from pwdlib import PasswordHash
from sqlalchemy import create_engine, String, Integer, Float, DateTime, ForeignKey, UniqueConstraint, select, desc
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker, Session

APP_DIR = os.path.dirname(__file__)
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./findship.db")
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)
JWT_SECRET = os.getenv("JWT_SECRET", "development-only-change-this-secret-please")
TOKEN_MINUTES = int(os.getenv("ACCESS_TOKEN_MINUTES", "720"))
AIS_PROVIDER = os.getenv("AIS_PROVIDER", "demo").lower()
APP_ENV = os.getenv("APP_ENV", "development").lower()
if APP_ENV == "production" and (len(JWT_SECRET) < 32 or JWT_SECRET.startswith(("development-only", "replace-"))):
    raise RuntimeError("Production requires a unique JWT_SECRET of at least 32 characters.")
AISHUB_API_KEY = os.getenv("AISHUB_API_KEY", "")
AIS_INGEST_TOKEN = os.getenv("AIS_INGEST_TOKEN", "")

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
password_hash = PasswordHash.recommended()
bearer = HTTPBearer(auto_error=False)

class Base(DeclarativeBase): pass
class Team(Base):
    __tablename__ = "teams"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)
    role: Mapped[str] = mapped_column(String(20), default="member")
    team: Mapped[Team] = relationship()
class Vessel(Base):
    __tablename__ = "vessels"
    id: Mapped[int] = mapped_column(primary_key=True)
    mmsi: Mapped[str] = mapped_column(String(9), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160), default="UNKNOWN")
    imo: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    vessel_type: Mapped[str] = mapped_column(String(80), default="Unknown")
    source: Mapped[str] = mapped_column(String(30), default="manual")
class FleetVessel(Base):
    __tablename__ = "fleet_vessels"
    __table_args__ = (UniqueConstraint("team_id", "vessel_id", name="uq_team_vessel"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)
    vessel_id: Mapped[int] = mapped_column(ForeignKey("vessels.id"), index=True)
    nickname: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    vessel: Mapped[Vessel] = relationship()
class Position(Base):
    __tablename__ = "vessel_positions"
    id: Mapped[int] = mapped_column(primary_key=True)
    vessel_id: Mapped[int] = mapped_column(ForeignKey("vessels.id"), index=True)
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    sog: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    cog: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    nav_status: Mapped[str] = mapped_column(String(40), default="unknown")
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)
    source: Mapped[str] = mapped_column(String(30), default="manual")

Base.metadata.create_all(engine)
app = FastAPI(title="Find Ship API", version="1.0.0", description="Team fleet vessel tracking API")
app.mount("/static", StaticFiles(directory=os.path.join(APP_DIR, "static")), name="static")

def db_session():
    db = SessionLocal()
    try: yield db
    finally: db.close()

def token_for(user: User):
    now = datetime.now(timezone.utc)
    return jwt.encode({"sub": str(user.id), "team_id": user.team_id, "role": user.role, "iat": now, "exp": now + timedelta(minutes=TOKEN_MINUTES)}, JWT_SECRET, algorithm="HS256")

def current_user(creds: HTTPAuthorizationCredentials = Depends(bearer), db: Session = Depends(db_session)) -> User:
    if not creds: raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    try:
        payload = jwt.decode(creds.credentials, JWT_SECRET, algorithms=["HS256"])
        user = db.get(User, int(payload["sub"]))
    except Exception: user = None
    if not user: raise HTTPException(status_code=401, detail="유효하지 않거나 만료된 토큰입니다.")
    return user

def require_admin(user: User = Depends(current_user)) -> User:
    if user.role != "admin": raise HTTPException(status_code=403, detail="팀 관리자 권한이 필요합니다.")
    return user

class RegisterIn(BaseModel):
    team_name: str = Field(min_length=2, max_length=120)
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=10, max_length=128)
class LoginIn(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=1, max_length=128)
class MemberIn(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=10, max_length=128)
class NicknameIn(BaseModel):
    nickname: Optional[str] = Field(default=None, max_length=160)
class AISIngestItem(BaseModel):
    mmsi: str = Field(pattern=r"^\d{9}$")
    name: str = Field(default="UNKNOWN", max_length=160)
    imo: Optional[str] = Field(default=None, max_length=10)
    vessel_type: str = Field(default="Unknown", max_length=80)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    sog: Optional[float] = Field(default=None, ge=0, le=102.2)
    cog: Optional[float] = Field(default=None, ge=0, le=360)
    nav_status: str = Field(default="unknown", max_length=40)
    observed_at: Optional[datetime] = None
class AISIngestBatch(BaseModel):
    items: list[AISIngestItem] = Field(min_length=1, max_length=500)
class VesselIn(BaseModel):
    mmsi: str = Field(pattern=r"^\d{9}$")
    name: str = Field(min_length=1, max_length=160)
    imo: Optional[str] = None
    vessel_type: str = "Unknown"
    lat: Optional[float] = Field(default=None, ge=-90, le=90)
    lon: Optional[float] = Field(default=None, ge=-180, le=180)
    sog: Optional[float] = Field(default=None, ge=0, le=102.2)
    cog: Optional[float] = Field(default=None, ge=0, le=360)

@app.get("/")
def home(): return FileResponse(os.path.join(APP_DIR, "static", "index.html"))
@app.get("/api/health")
def health(): return {"status":"ok", "provider": AIS_PROVIDER, "provider_ready": bool(AISHUB_API_KEY) if AIS_PROVIDER == "aishub" else False}

@app.post("/api/auth/register")
def register(data: RegisterIn, db: Session = Depends(db_session)):
    email = data.email.strip().lower()
    if db.scalar(select(User).where(User.email == email)): raise HTTPException(409, "이미 등록된 이메일입니다.")
    team = Team(name=data.team_name.strip()); db.add(team); db.flush()
    user = User(email=email, password_hash=password_hash.hash(data.password), team_id=team.id, role="admin")
    db.add(user); db.commit(); db.refresh(user)
    return {"access_token": token_for(user), "token_type":"bearer", "user":{"email":user.email,"role":user.role,"team_id":user.team_id,"team_name":team.name}}
@app.post("/api/auth/login")
def login(data: LoginIn, db: Session = Depends(db_session)):
    user = db.scalar(select(User).where(User.email == data.email.strip().lower()))
    if not user or not password_hash.verify(data.password, user.password_hash): raise HTTPException(401, "이메일 또는 비밀번호가 올바르지 않습니다.")
    return {"access_token":token_for(user),"token_type":"bearer","user":{"email":user.email,"role":user.role,"team_id":user.team_id,"team_name":user.team.name}}
@app.get("/api/me")
def me(user: User = Depends(current_user)):
    return {"email":user.email,"role":user.role,"team_id":user.team_id,"team_name":user.team.name}

@app.post("/api/team/members")
def add_member(data: MemberIn, admin: User = Depends(require_admin), db: Session = Depends(db_session)):
    email=data.email.strip().lower()
    if db.scalar(select(User).where(User.email==email)): raise HTTPException(409,"이미 등록된 이메일입니다.")
    member=User(email=email,password_hash=password_hash.hash(data.password),team_id=admin.team_id,role="member")
    db.add(member); db.commit(); return {"email":email,"role":"member"}
@app.get("/api/team/members")
def members(user: User = Depends(current_user), db: Session = Depends(db_session)):
    return [{"email":u.email,"role":u.role} for u in db.scalars(select(User).where(User.team_id==user.team_id)).all()]

@app.get("/api/fleet")
def get_fleet(user: User = Depends(current_user), db: Session = Depends(db_session)):
    rows=db.scalars(select(FleetVessel).where(FleetVessel.team_id==user.team_id)).all()
    result=[]
    for row in rows:
        v=row.vessel; p=db.scalar(select(Position).where(Position.vessel_id==v.id).order_by(desc(Position.observed_at)).limit(1))
        result.append(vessel_dict(v,p,row))
    return result

def vessel_dict(v,p=None,f=None):
    age_seconds = None
    freshness = "no_position"
    if p:
        observed = p.observed_at
        if observed.tzinfo is None:
            observed = observed.replace(tzinfo=timezone.utc)
        age_seconds = max(0, int((datetime.now(timezone.utc) - observed).total_seconds()))
        freshness = "fresh" if age_seconds <= 1800 else ("stale" if age_seconds <= 21600 else "old")
    return {"mmsi":v.mmsi,"name":v.name,"imo":v.imo,"vessel_type":v.vessel_type,"source":v.source,"nickname":f.nickname if f else None,
            "position":{"lat":p.lat,"lon":p.lon,"sog":p.sog,"cog":p.cog,"nav_status":p.nav_status,"observed_at":p.observed_at.isoformat(),"source":p.source,"age_seconds":age_seconds,"freshness":freshness} if p else None}

@app.post("/api/fleet")
def add_vessel(data: VesselIn, user: User = Depends(current_user), db: Session = Depends(db_session)):
    v=db.scalar(select(Vessel).where(Vessel.mmsi==data.mmsi))
    if not v:
        v=Vessel(mmsi=data.mmsi,name=data.name.strip(),imo=data.imo,vessel_type=data.vessel_type,source="manual"); db.add(v); db.flush()
    existing=db.scalar(select(FleetVessel).where(FleetVessel.team_id==user.team_id,FleetVessel.vessel_id==v.id))
    if existing: raise HTTPException(409,"이미 팀 Fleet에 등록된 선박입니다.")
    f=FleetVessel(team_id=user.team_id,vessel_id=v.id); db.add(f)
    if data.lat is not None and data.lon is not None:
        db.add(Position(vessel_id=v.id,lat=data.lat,lon=data.lon,sog=data.sog,cog=data.cog,nav_status="unknown",source="manual"))
    db.commit(); return {"ok":True,"mmsi":v.mmsi}
@app.patch("/api/fleet/{mmsi}/nickname")
def update_nickname(mmsi: str, data: NicknameIn, user: User = Depends(current_user), db: Session = Depends(db_session)):
    v=db.scalar(select(Vessel).where(Vessel.mmsi==mmsi))
    if not v: raise HTTPException(404,"선박을 찾을 수 없습니다.")
    f=db.scalar(select(FleetVessel).where(FleetVessel.team_id==user.team_id,FleetVessel.vessel_id==v.id))
    if not f: raise HTTPException(404,"팀 Fleet에 등록되지 않은 선박입니다.")
    f.nickname=data.nickname.strip() if data.nickname and data.nickname.strip() else None
    db.commit()
    return {"ok":True,"mmsi":mmsi,"nickname":f.nickname}

@app.delete("/api/fleet/{mmsi}")
def remove_vessel(mmsi: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    v=db.scalar(select(Vessel).where(Vessel.mmsi==mmsi))
    if not v: raise HTTPException(404,"선박을 찾을 수 없습니다.")
    f=db.scalar(select(FleetVessel).where(FleetVessel.team_id==user.team_id,FleetVessel.vessel_id==v.id))
    if not f: raise HTTPException(404,"팀 Fleet에 등록되지 않은 선박입니다.")
    db.delete(f); db.commit(); return {"ok":True}

@app.get("/api/vessels/search")
def search_vessels(q: str = Query(min_length=1,max_length=100), user: User = Depends(current_user), db: Session = Depends(db_session)):
    term=f"%{q.strip()}%"
    rows=db.scalars(select(Vessel).where((Vessel.name.ilike(term))|(Vessel.mmsi.ilike(term))|(Vessel.imo.ilike(term))).limit(50)).all()
    return [{"mmsi":v.mmsi,"name":v.name,"imo":v.imo,"vessel_type":v.vessel_type,"source":v.source,"catalog_scope":"local_database"} for v in rows]
@app.get("/api/vessels/{mmsi}")
def vessel_detail(mmsi: str, user: User = Depends(current_user), db: Session = Depends(db_session)):
    v=db.scalar(select(Vessel).where(Vessel.mmsi==mmsi))
    if not v: raise HTTPException(404,"선박을 찾을 수 없습니다.")
    p=db.scalar(select(Position).where(Position.vessel_id==v.id).order_by(desc(Position.observed_at)).limit(1))
    return vessel_dict(v,p)
@app.get("/api/vessels/{mmsi}/track")
def vessel_track(mmsi: str, limit: int=Query(default=200,ge=1,le=2000), user: User=Depends(current_user), db: Session=Depends(db_session)):
    v=db.scalar(select(Vessel).where(Vessel.mmsi==mmsi))
    if not v: raise HTTPException(404,"선박을 찾을 수 없습니다.")
    rows=db.scalars(select(Position).where(Position.vessel_id==v.id).order_by(desc(Position.observed_at)).limit(limit)).all()
    return [{"lat":p.lat,"lon":p.lon,"sog":p.sog,"cog":p.cog,"observed_at":p.observed_at.isoformat(),"source":p.source} for p in reversed(rows)]
@app.get("/api/map/positions")
def map_positions(user: User=Depends(current_user), db: Session=Depends(db_session)):
    rows=db.scalars(select(FleetVessel).where(FleetVessel.team_id==user.team_id)).all(); out=[]
    for row in rows:
        p=db.scalar(select(Position).where(Position.vessel_id==row.vessel_id).order_by(desc(Position.observed_at)).limit(1))
        if p: out.append(vessel_dict(row.vessel,p,row))
    return {"items":out,"provider":AIS_PROVIDER,"data_mode":"demo" if AIS_PROVIDER=="demo" else "provider_pending"}

@app.post("/api/admin/demo-seed")
def demo_seed(admin: User=Depends(require_admin), db: Session=Depends(db_session)):
    samples=[("440123456","BLUE OCEAN","9876543","Container Ship",35.10,129.10,12.5,45),("440234567","PACIFIC STAR","9765432","Bulk Carrier",34.70,130.40,10.2,90),("440345678","KOREA TRADER","9654321","Tanker",35.45,129.40,0,0),("440456789","EASTERN WIND","9543210","General Cargo",36.10,131.00,14.1,180),("440567890","SEA HORIZON","9432109","LNG Carrier",34.90,128.70,0,0)]
    count=0
    for m,n,imo,t,lat,lon,sog,cog in samples:
        v=db.scalar(select(Vessel).where(Vessel.mmsi==m))
        if not v: v=Vessel(mmsi=m,name=n,imo=imo,vessel_type=t,source="demo"); db.add(v); db.flush()
        f=db.scalar(select(FleetVessel).where(FleetVessel.team_id==admin.team_id,FleetVessel.vessel_id==v.id))
        if not f: db.add(FleetVessel(team_id=admin.team_id,vessel_id=v.id)); count+=1
        if not db.scalar(select(Position).where(Position.vessel_id==v.id)):
            db.add(Position(vessel_id=v.id,lat=lat,lon=lon,sog=sog,cog=cog,nav_status="underway" if sog else "moored",source="demo"))
    db.commit(); return {"added":count,"notice":"샘플 위치이며 실제 AIS 데이터가 아닙니다."}

@app.get("/api/provider/status")
def provider_status(user: User=Depends(current_user)):
    if AIS_PROVIDER=="aishub":
        return {"provider":"AISHub","configured":bool(AISHUB_API_KEY),"ready":False,"message":"AISHub는 자체 AIS 수신기 운영·데이터 공유 등 이용 자격 확인이 필요합니다. 이 빌드에는 수신 워커가 아직 연결되지 않았습니다."}
    if AIS_PROVIDER=="aisstream":
        return {"provider":"AISStream","configured":False,"ready":False,"message":"2026-12-31 서비스 종료 예정 및 신규 키 발급 중단으로 신규 운영 연결에 권장하지 않습니다."}
    return {"provider":"demo","configured":True,"ready":False,"message":"현재 샘플/수동 입력 모드입니다. 전 세계 실시간 AIS 수신은 연결되지 않았습니다.","global_search":False,"live_positions":False,"ingest_endpoint":"/api/ingest/ais","ingest_configured":bool(AIS_INGEST_TOKEN)}



@app.post("/api/ingest/ais")
def ingest_ais(batch: AISIngestBatch, x_ingest_token: str = Header(default=""), db: Session = Depends(db_session)):
    """Accept normalized AIS observations from an authorized upstream adapter."""
    if not AIS_INGEST_TOKEN:
        raise HTTPException(503, "AIS 수신 연동 토큰이 설정되지 않았습니다.")
    if not hmac.compare_digest(x_ingest_token, AIS_INGEST_TOKEN):
        raise HTTPException(401, "AIS 수신 인증에 실패했습니다.")
    inserted = 0
    for item in batch.items:
        vessel = db.scalar(select(Vessel).where(Vessel.mmsi == item.mmsi))
        if not vessel:
            vessel = Vessel(mmsi=item.mmsi, name=item.name.strip() or "UNKNOWN", imo=item.imo,
                            vessel_type=item.vessel_type, source="ais")
            db.add(vessel)
            db.flush()
        else:
            if item.name and item.name != "UNKNOWN": vessel.name = item.name.strip()
            if item.imo: vessel.imo = item.imo
            if item.vessel_type and item.vessel_type != "Unknown": vessel.vessel_type = item.vessel_type
            vessel.source = "ais"
        observed = item.observed_at or datetime.now(timezone.utc)
        if observed.tzinfo is None: observed = observed.replace(tzinfo=timezone.utc)
        db.add(Position(vessel_id=vessel.id, lat=item.lat, lon=item.lon, sog=item.sog, cog=item.cog,
                        nav_status=item.nav_status, observed_at=observed, source="ais"))
        inserted += 1
    db.commit()
    return {"accepted": inserted, "source": "ais", "note": "수신된 위치는 제공자의 품질·지연·권한 조건을 따릅니다."}


from fastapi.responses import HTMLResponse

class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=10, max_length=128)

@app.post("/api/auth/change-password")
def change_password(data: ChangePasswordIn, user: User = Depends(current_user), db: Session = Depends(db_session)):
    if not password_hash.verify(data.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="현재 비밀번호가 일치하지 않습니다.")
    user.password_hash = password_hash.hash(data.new_password)
    db.add(user)
    db.commit()
    return {"status": "ok", "message": "비밀번호가 성공적으로 변경되었습니다."}

@app.get("/manifest.json")
def manifest():
    return FileResponse(os.path.join(APP_DIR, "static", "manifest.json"), media_type="application/manifest+json")

@app.get("/sw.js")
def service_worker():
    return FileResponse(os.path.join(APP_DIR, "static", "sw.js"), media_type="application/javascript")

@app.get("/privacy", response_class=HTMLResponse)
def privacy_policy():
    return """<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>UNISTAR SHIP 개인정보 처리방침</title><style>body{font-family:sans-serif;max-width:720px;margin:40px auto;padding:0 20px;line-height:1.7;color:#172b3a}</style></head><body><h1>UNISTAR SHIP 개인정보 처리방침 및 면책 안내</h1><p>본 애플리케이션(UNISTAR SHIP)은 팀 단위 선박 및 Fleet 관리 목적으로 운영됩니다.</p><h3>1. 수집하는 개인정보 항목</h3><p>회원 가입 및 팀원 계정 관리를 위해 이메일 주소와 암호화된 비밀번호를 수집·보관합니다.</p><h3>2. 개인정보의 보유 및 파기</h3><p>수집된 계정 정보는 서비스 이용 기간 동안 안전하게 암호화되어 보관되며, 계정 삭제 요청 시 지체 없이 파기됩니다.</p><h3>3. 항해 및 안전 관련 면책 조항</h3><p>본 서비스에 표시되는 선박 위치 정보는 데이터 수신 환경에 따라 지연되거나 오차가 발생할 수 있으므로, 실제 항해, 충돌 회피, 인명 안전 판단 목적으로 사용할 수 없습니다.</p></body></html>"""
@app.get("/.well-known/assetlinks.json")
def assetlinks():
    return FileResponse(os.path.join(APP_DIR, "static", "assetlinks.json"), media_type="application/json")
