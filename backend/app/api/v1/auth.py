import hashlib
import secrets
import sqlite3
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from backend.app.app_state import get_app_state
from backend.app.config import get_settings
from backend.app.auth.rate_limit import LoginRateLimiter


router = APIRouter(prefix="/auth", tags=["auth"])
_settings = get_settings()
_login_rate_limiter = LoginRateLimiter(
    _settings.login_rate_limit_attempts,
    _settings.login_rate_limit_window_seconds,
)
_registration_rate_limiter = LoginRateLimiter(
    _settings.login_rate_limit_attempts,
    _settings.login_rate_limit_window_seconds,
)
_reauth_rate_limiter = LoginRateLimiter(
    _settings.login_rate_limit_attempts,
    _settings.login_rate_limit_window_seconds,
)


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=8, max_length=128)
    display_name: str | None = Field(default=None, max_length=150)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)


class AuthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    access_token: str
    user: dict


class PasskeyAuthenticationOptionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)


class PasskeyAuthenticationVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    challenge_record_id: str = Field(min_length=1, max_length=128)
    assertion: dict


class RecoveryCodesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=1, max_length=128)


class PasskeyRegistrationOptionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=1, max_length=128)


class PasskeyRevokeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=1, max_length=128)


class PasskeyRegistrationVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    challenge_record_id: str = Field(min_length=1, max_length=128)
    credential: dict
    name: str | None = Field(default=None, max_length=128)


def get_current_user(
    authorization: str | None = Header(default=None),
) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail={
                "code": "UNAUTHORIZED",
                "message": "A valid bearer token is required",
            },
        )
    token = authorization[len("Bearer "):].strip()
    if not token:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "UNAUTHORIZED",
                "message": "A valid bearer token is required",
            },
        )
    try:
        return get_app_state().identity.resolve_token(token)
    except LookupError:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "UNAUTHORIZED",
                "message": "The session is invalid or expired",
            },
        ) from None


def get_optional_current_user(
    authorization: str | None = Header(default=None),
) -> dict | None:
    """Resolve an optional session without accepting invalid bearer credentials."""
    if authorization is None:
        return None
    if not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail={
                "code": "UNAUTHORIZED",
                "message": "A valid bearer token is required",
            },
        )
    token = authorization[len("Bearer "):].strip()
    if not token:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "UNAUTHORIZED",
                "message": "A valid bearer token is required",
            },
        )
    try:
        return get_app_state().identity.resolve_token(token)
    except LookupError:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "UNAUTHORIZED",
                "message": "The session is invalid or expired",
            },
        ) from None


@router.post("/register", response_model=dict)
async def register(
    request: RegisterRequest,
    http_request: Request,
) -> dict:
    client = http_request.client
    if client is None or not client.host:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "CLIENT_ADDRESS_UNAVAILABLE",
                "message": "Registration is temporarily unavailable",
            },
        )

    rate_limit_key = client.host
    if not _registration_rate_limiter.check_and_record(rate_limit_key):
        raise HTTPException(
            status_code=429,
            detail={
                "code": "REGISTRATION_RATE_LIMITED",
                "message": "Too many registration attempts",
            },
        )


    try:
        user = get_app_state().identity.register(
            email=request.email,
            password=request.password,
            display_name=request.display_name,
        )
    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "INVALID_REGISTRATION",
                "message": str(error),
            },
        ) from None
    return {"user": user}


@router.post("/login", response_model=AuthResponse)
async def login(request: LoginRequest) -> AuthResponse:
    key = request.email.strip().lower()
    if not _login_rate_limiter.check_and_record(key):
        raise HTTPException(
            status_code=429,
            detail={
                "code": "LOGIN_RATE_LIMITED",
                "message": "Too many login attempts",
            },
        )
    try:
        user, token = get_app_state().identity.authenticate(
            email=request.email,
            password=request.password,
        )
    except ValueError:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "INVALID_CREDENTIALS",
                "message": "Invalid email or password",
            },
        ) from None
    _login_rate_limiter.reset(key)
    return AuthResponse(access_token=token, user=user)


@router.post("/passkeys/registration/options", response_model=dict)
async def create_passkey_registration_options(
    request: PasskeyRegistrationOptionsRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    key = user["email"].strip().lower()

    if not _reauth_rate_limiter.check_and_record(key):
        raise HTTPException(
            status_code=429,
            detail={
                "code": "REAUTHENTICATION_RATE_LIMITED",
                "message": "Too many password confirmation attempts",
            },
        )

    state = get_app_state()
    if not state.identity.verify_password(
        user_id=user["id"],
        password=request.password,
    ):
        raise HTTPException(
            status_code=401,
            detail={
                "code": "REAUTHENTICATION_REQUIRED",
                "message": "Password confirmation failed",
            },
        )

    _reauth_rate_limiter.reset(key)
    service = state.webauthn_service
    try:
        return service.create_registration_options(
            user_id=user["id"],
            user_name=user["email"],
            user_display_name=user.get("display_name") or user["email"],
        )
    except PermissionError as error:
        if str(error) == "WebAuthn is not enabled or configured":
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "WEBAUTHN_UNAVAILABLE",
                    "message": "Passkey registration is not currently available",
                },
            ) from None
        raise HTTPException(
            status_code=400,
            detail={
                "code": "WEBAUTHN_REGISTRATION_REJECTED",
                "message": "Passkey registration could not be started",
            },
        ) from None
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "INVALID_PASSKEY_REGISTRATION",
                "message": "Passkey registration details are invalid",
            },
        ) from None


@router.post("/passkeys/registration/verify", response_model=dict)
async def verify_passkey_registration(
    request: PasskeyRegistrationVerifyRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    service = get_app_state().webauthn_service
    try:
        credential = service.verify_registration(
            user_id=user["id"],
            challenge_record_id=request.challenge_record_id,
            credential=request.credential,
            name=request.name,
        )
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "WEBAUTHN_CHALLENGE_NOT_FOUND",
                "message": "The passkey registration challenge was not found",
            },
        ) from None
    except sqlite3.IntegrityError:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "PASSKEY_ALREADY_REGISTERED",
                "message": "This passkey is already registered",
            },
        ) from None
    except PermissionError as error:
        if str(error) == "WebAuthn is not enabled or configured":
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "WEBAUTHN_UNAVAILABLE",
                    "message": "Passkey registration is not currently available",
                },
            ) from None
        raise HTTPException(
            status_code=400,
            detail={
                "code": "WEBAUTHN_REGISTRATION_REJECTED",
                "message": "Passkey registration could not be verified",
            },
        ) from None
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "INVALID_PASSKEY_REGISTRATION",
                "message": "Passkey registration details are invalid",
            },
        ) from None

    # Never expose credential IDs, public keys, or internal user identifiers.
    return {
        "passkey": {
            "id": credential["id"],
            "name": credential["name"],
            "device_type": credential["device_type"],
            "backed_up": credential["backed_up"],
            "created_at": credential["created_at"],
            "transports": credential["transports"],
        }
    }


@router.post(
    "/passkeys/authentication/options",
    response_model=dict,
)
async def create_passkey_authentication_options(
    request: PasskeyAuthenticationOptionsRequest,
) -> dict:
    key = request.email.strip().lower()

    if not _login_rate_limiter.check_and_record(key):
        raise HTTPException(
            status_code=429,
            detail={
                "code": "LOGIN_RATE_LIMITED",
                "message": "Too many login attempts",
            },
        )

    state = get_app_state()
    user = state.identity.get_user_by_email(key)

    if user is None:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "INVALID_PASSKEY_CREDENTIALS",
                "message": "Passkey sign-in could not be started",
            },
        )

    try:
        options = state.webauthn_service.create_authentication_options(
            user_id=user["id"],
        )
        return options
    except PermissionError as error:
        if str(error) == "WebAuthn is not enabled or configured":
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "WEBAUTHN_UNAVAILABLE",
                    "message": "Passkey sign-in is not currently available",
                },
            ) from None

        raise HTTPException(
            status_code=401,
            detail={
                "code": "INVALID_PASSKEY_CREDENTIALS",
                "message": "Passkey sign-in could not be started",
            },
        ) from None
    except (ValueError, LookupError):
        raise HTTPException(
            status_code=401,
            detail={
                "code": "INVALID_PASSKEY_CREDENTIALS",
                "message": "Passkey sign-in could not be started",
            },
        ) from None


@router.post(
    "/passkeys/authentication/verify",
    response_model=AuthResponse,
)
async def verify_passkey_authentication(
    request: PasskeyAuthenticationVerifyRequest,
) -> AuthResponse:
    key = request.email.strip().lower()

    if not _login_rate_limiter.check_and_record(key):
        raise HTTPException(
            status_code=429,
            detail={
                "code": "LOGIN_RATE_LIMITED",
                "message": "Too many login attempts",
            },
        )

    state = get_app_state()
    user = state.identity.get_user_by_email(key)

    if user is None:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "INVALID_PASSKEY_CREDENTIALS",
                "message": "Invalid passkey credentials",
            },
        )

    try:
        state.webauthn_service.verify_authentication(
            user_id=user["id"],
            challenge_record_id=request.challenge_record_id,
            assertion=request.assertion,
        )
        authenticated_user, token = state.identity.create_session(user["id"])
    except PermissionError as error:
        if str(error) == "WebAuthn is not enabled or configured":
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "WEBAUTHN_UNAVAILABLE",
                    "message": "Passkey sign-in is not currently available",
                },
            ) from None

        raise HTTPException(
            status_code=401,
            detail={
                "code": "INVALID_PASSKEY_CREDENTIALS",
                "message": "Invalid passkey credentials",
            },
        ) from None
    except (LookupError, ValueError):
        raise HTTPException(
            status_code=401,
            detail={
                "code": "INVALID_PASSKEY_CREDENTIALS",
                "message": "Invalid passkey credentials",
            },
        ) from None

    _login_rate_limiter.reset(key)
    return AuthResponse(access_token=token, user=authenticated_user)


@router.post("/passkeys/recovery-codes", response_model=dict)
async def create_passkey_recovery_codes(
    request: RecoveryCodesRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    """Rotate one-time recovery codes after password reauthentication.

    Plaintext codes are returned only in this response; the database stores
    only SHA-256 digests. Reissuing invalidates every previously unused code.
    """
    key = user["email"].strip().lower()
    if not _reauth_rate_limiter.check_and_record(key):
        raise HTTPException(
            status_code=429,
            detail={
                "code": "REAUTHENTICATION_RATE_LIMITED",
                "message": "Too many recovery-code generation attempts",
            },
        )

    state = get_app_state()
    if not state.identity.verify_password(
        user_id=user["id"],
        password=request.password,
    ):
        raise HTTPException(
            status_code=401,
            detail={
                "code": "REAUTHENTICATION_REQUIRED",
                "message": "Password confirmation failed",
            },
        )

    codes = [secrets.token_urlsafe(24) for _ in range(10)]
    digests = [
        hashlib.sha256(code.encode("ascii")).hexdigest()
        for code in codes
    ]
    state.webauthn.replace_recovery_codes(user["id"], digests)
    _reauth_rate_limiter.reset(key)
    return {"recovery_codes": codes, "remaining": len(codes)}


@router.get("/passkeys/recovery-codes/status", response_model=dict)
async def get_passkey_recovery_code_status(
    user: dict = Depends(get_current_user),
) -> dict:
    """Return only the number of unused recovery codes, never their digests."""
    return {
        "remaining": get_app_state().webauthn.count_active_recovery_codes(
            user["id"]
        )
    }


@router.get("/passkeys", response_model=list[dict])
async def list_passkeys(
    user: dict = Depends(get_current_user),
) -> list[dict]:
    """List the owner's passkeys without exposing credential IDs or public keys."""
    credentials = get_app_state().webauthn.list_credentials(
        user["id"],
        include_revoked=True,
    )
    return [
        {
            "id": item["id"],
            "name": item["name"],
            "device_type": item["device_type"],
            "backed_up": item["backed_up"],
            "created_at": item["created_at"],
            "last_used_at": item["last_used_at"],
            "revoked_at": item["revoked_at"],
            "transports": item["transports"],
        }
        for item in credentials
    ]


@router.delete("/passkeys/{credential_record_id}", response_model=dict)
async def revoke_passkey(
    credential_record_id: UUID,
    request: PasskeyRevokeRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    """Revoke one passkey belonging to the authenticated owner after password reauthentication."""
    key = user["email"].strip().lower()
    if not _reauth_rate_limiter.check_and_record(key):
        raise HTTPException(
            status_code=429,
            detail={
                "code": "REAUTHENTICATION_RATE_LIMITED",
                "message": "Too many passkey revocation attempts",
            },
        )
    if not get_app_state().identity.verify_password(
        user_id=user["id"],
        password=request.password,
    ):
        raise HTTPException(
            status_code=401,
            detail={
                "code": "REAUTHENTICATION_REQUIRED",
                "message": "Password confirmation failed",
            },
        )
    _reauth_rate_limiter.reset(key)
    try:
        credential = get_app_state().webauthn.revoke_credential(
            user["id"],
            str(credential_record_id),
        )
    except LookupError:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "PASSKEY_NOT_FOUND",
                "message": "The requested passkey was not found",
            },
        ) from None
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "INVALID_PASSKEY_REFERENCE",
                "message": "The passkey reference is invalid",
            },
        ) from None
    return {
        "status": "revoked",
        "passkey": {
            "id": credential["id"],
            "name": credential["name"],
            "revoked_at": credential["revoked_at"],
        },
    }


@router.post("/logout")
async def logout(
    authorization: str | None = Header(default=None),
) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail={
                "code": "UNAUTHORIZED",
                "message": "A valid bearer token is required",
            },
        )
    token = authorization[len("Bearer "):].strip()
    if not token:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "UNAUTHORIZED",
                "message": "A valid bearer token is required",
            },
        )
    state = get_app_state()
    try:
        owner = state.identity.resolve_token(token)
    except LookupError:
        owner = None
    if owner is not None:
        state.voice_sessions.revoke_owner(owner["id"])
        # The lifecycle adapter may be Redis-backed; await it so logout cannot
        # report success while shared AGLI sessions remain active.
        await state.agli_live_lifecycle.revoke_owner(owner["id"])
    state.identity.revoke_token(token)
    return {"status": "logged_out"}


@router.get("/security-events", response_model=list[dict])
async def list_session_security_events(
    limit: int = 50,
    before_occurred_at: str | None = None,
    before_event_id: UUID | None = None,
    user: dict = Depends(get_current_user),
) -> list[dict]:
    """Return the authenticated owner's recent session security history."""
    try:
        return list(get_app_state().session_security_events.list_owned(
            user["id"],
            limit=limit,
            before_occurred_at=before_occurred_at,
            before_event_id=str(before_event_id) if before_event_id else None,
        ))
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "INVALID_SESSION_EVENT_CURSOR",
                "message": "Session event pagination parameters are invalid",
            },
        ) from None


@router.get("/sessions", response_model=list[dict])
async def list_active_sessions(
    authorization: str | None = Header(default=None),
    user: dict = Depends(get_current_user),
) -> list[dict]:
    """List the authenticated owner's active sessions, marking this request's session."""
    token = authorization[len("Bearer "):].strip()
    return list(get_app_state().identity.list_owned_sessions(user["id"], token))


@router.delete("/sessions/{session_ref}", response_model=dict)
async def revoke_owned_session(
    session_ref: UUID,
    authorization: str | None = Header(default=None),
    user: dict = Depends(get_current_user),
) -> dict:
    """Revoke one selected session belonging to the authenticated owner."""
    token = authorization[len("Bearer "):].strip()
    try:
        revoked = get_app_state().identity.revoke_owned_session(
            user["id"], str(session_ref), token
        )
    except ValueError:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "CURRENT_SESSION_CANNOT_BE_REVOKED",
                "message": "Use logout to end the session making this request",
            },
        ) from None
    if not revoked:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "SESSION_NOT_FOUND",
                "message": "The requested active session was not found",
            },
        )
    # Voice sessions are owner-scoped; revoking an account session closes all
    # active voice sessions so no microphone/audio work outlives authentication.
    state = get_app_state()
    state.voice_sessions.revoke_owner(user["id"])
    await state.agli_live_lifecycle.revoke_owner(user["id"])
    return {"status": "revoked", "session_ref": str(session_ref)}


@router.get("/me", response_model=dict)
async def me(user: dict = Depends(get_current_user)) -> dict:
    return {"user": user}


@router.delete("/me")
async def delete_account(
    user: dict = Depends(get_current_user),
) -> dict:
    state = get_app_state()
    state.voice_sessions.revoke_owner(user["id"])
    await state.agli_live_lifecycle.revoke_owner(user["id"])
    state.identity.delete_user(user["id"])
    return {"deleted": True}
