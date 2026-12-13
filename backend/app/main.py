import os
from datetime import datetime, timedelta, timezone
from typing import Annotated, Optional
from uuid import UUID, uuid4

import bcrypt
import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import JSON, DateTime, String, Text, UniqueConstraint, create_engine, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


def database_url() -> str:
    url = os.getenv("DATABASE_URL") or os.getenv(
        "ConnectionStrings__Default",
        "postgresql+psycopg://focusberry:focusberry@localhost:5432/focusberry",
    )
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://") and "+psycopg" not in url:
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    elif ";" in url:
        parts = dict(part.strip().split("=", 1) for part in url.split(";") if "=" in part)
        host = parts.get("Host", "localhost")
        port = parts.get("Port", "5432")
        database = parts.get("Database", "focusberry")
        username = parts.get("Username", "focusberry")
        password = parts.get("Password", "focusberry")
        url = f"postgresql+psycopg://{username}:{password}@{host}:{port}/{database}"
    return url


JWT_SECRET = os.getenv("JWT_SECRET") or os.getenv("Jwt__Secret")
JWT_ISSUER = os.getenv("JWT_ISSUER") or os.getenv("Jwt__Issuer", "Focusberry")
JWT_AUDIENCE = os.getenv("JWT_AUDIENCE") or os.getenv("Jwt__Audience", "Focusberry")


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("email", name="uq_users_email"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )


class UserState(Base):
    __tablename__ = "states"

    user_id: Mapped[UUID] = mapped_column(primary_key=True)
    data: Mapped[str] = mapped_column(
        JSONB().with_variant(Text, "sqlite"), nullable=False, default="{}"
    )
    version: Mapped[int] = mapped_column(nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )


engine = create_engine(database_url(), pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class SyncRequest(BaseModel):
    data: str = Field(min_length=1, max_length=5_000_000)
    version: int = Field(ge=0)


class AuthResponse(BaseModel):
    token: str
    userId: UUID
    email: str


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def create_token(user: User) -> str:
    if not JWT_SECRET or len(JWT_SECRET) < 32:
        raise RuntimeError("JWT_SECRET must be configured and at least 32 characters long.")
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "email": user.email,
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
        "iat": now,
        "exp": now + timedelta(days=30),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


def get_user_id(authorization: Annotated[Optional[str], Header()] = None) -> UUID:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Unauthorized")
    token = authorization.removeprefix("Bearer ").strip()
    try:
        payload = jwt.decode(
            token,
            JWT_SECRET,
            algorithms=["HS256"],
            issuer=JWT_ISSUER,
            audience=JWT_AUDIENCE,
        )
        return UUID(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Unauthorized")


cors_origins = [
    origin.strip()
    for origin in (
        os.getenv("CORS_ORIGINS")
        or os.getenv("Cors__Origins")
        or "http://localhost:5173"
    ).split(",")
    if origin.strip()
]

app = FastAPI(title="Focusberry API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def startup():
    if not JWT_SECRET or len(JWT_SECRET) < 32:
        raise RuntimeError("JWT_SECRET must be configured and at least 32 characters long.")
    Base.metadata.create_all(engine)


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "focusberry-api"}


@app.post("/api/auth/register")
def register(request: RegisterRequest, db: Session = Depends(get_db)):
    email = str(request.email).strip().lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists.")

    user = User(
        id=uuid4(),
        email=email,
        password_hash=bcrypt.hashpw(request.password.encode(), bcrypt.gensalt()).decode(),
    )
    db.add(user)
    db.flush()
    db.add(UserState(user_id=user.id, data="{}", version=0))
    db.commit()
    db.refresh(user)
    return AuthResponse(token=create_token(user), userId=user.id, email=user.email)


@app.post("/api/auth/login")
def login(request: LoginRequest, db: Session = Depends(get_db)):
    email = str(request.email).strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    if user is None or not bcrypt.checkpw(request.password.encode(), user.password_hash.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Unauthorized")
    return AuthResponse(token=create_token(user), userId=user.id, email=user.email)


@app.get("/api/me")
def me(
    user_id: UUID = Depends(get_user_id),
    db: Session = Depends(get_db),
):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    return {"id": user.id, "email": user.email, "createdAt": user.created_at}


@app.get("/api/sync")
def get_sync(
    user_id: UUID = Depends(get_user_id),
    db: Session = Depends(get_db),
):
    state = db.get(UserState, user_id)
    if state is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    return {"data": state.data, "version": state.version, "updatedAt": state.updated_at}


@app.put("/api/sync")
def put_sync(
    request: SyncRequest,
    user_id: UUID = Depends(get_user_id),
    db: Session = Depends(get_db),
):
    state = db.get(UserState, user_id)
    if state is None:
        state = UserState(user_id=user_id)
        db.add(state)

    if request.version >= state.version:
        state.data = request.data
        state.version = request.version
        state.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(state)

    return {"data": state.data, "version": state.version, "updatedAt": state.updated_at}
