"""
Supabase Credential & Identity Verification Service (NFR-01, NFR-02).
Executes strictly on the FastAPI backend over HTTPS/TLS against public.app_users.
"""
import os
from pathlib import Path
from urllib.parse import quote
from dotenv import load_dotenv
from fastapi import HTTPException
import httpx
from app.schemas.auth import RegisterRequestSchema, SessionUserSchema, UserRole
from app.services.crypto_service import (
    _get_jwt_secret,
    decrypt_aes256,
    encrypt_aes256,
    hash_password,
    password_hash_fingerprint,
    sign_password_reset_token,
    sign_session_jwt,
    verify_password,
    verify_password_reset_token,
    verify_session_jwt,
)
from app.services.email_service import resolve_reset_base_url, send_password_reset_email

PROTECTED_DEMO_USERNAMES = {"dr.silva", "245001k", "245017p", "admin"}
GENERIC_RESET_MESSAGE = (
    "If an active account matches that email or username, a 15-minute password reset link has been sent."
)

# Load environment variables once at import without overriding existing process env vars
_backend_env = Path(__file__).resolve().parent.parent.parent / ".env"
_frontend_env = Path(__file__).resolve().parent.parent.parent.parent / "frontend" / ".env"
if _backend_env.exists():
    load_dotenv(_backend_env, override=False)
elif _frontend_env.exists():
    load_dotenv(_frontend_env, override=False)


def _escape_ilike(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _get_supabase_config() -> tuple[str, str] | None:
    url = (os.getenv("SUPABASE_URL") or os.getenv("NEXT_PUBLIC_SUPABASE_URL") or "").strip()
    key = (
        os.getenv("SUPABASE_SECRET_KEY")
        or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
        or os.getenv("SUPABASE_PUBLISHABLE_KEY")
        or os.getenv("NEXT_PUBLIC_SUPABASE_ANON_KEY")
        or ""
    ).strip()
    if not url or not key:
        return None
    return url.rstrip("/"), key


async def authenticate_with_supabase(
    identifier: str,
    password: str,
    expected_role: UserRole,
) -> tuple[bool, SessionUserSchema | None, str | None, str | None]:
    """
    Verifies user credentials against Supabase public.app_users.
    Returns (ok, user, jwt_token, error).
    """
    cfg = _get_supabase_config()
    if not cfg:
        return (
            False,
            None,
            None,
            "Supabase is not configured on the backend. Add SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY in SYSTEM/backend/.env.",
        )

    base_url, api_key = cfg
    clean_id = identifier.strip().lower()
    if not clean_id:
        return False, None, None, "Invalid username or password."
    encoded_id = quote(_escape_ilike(clean_id), safe="")
    query_url = (
        f"{base_url}/rest/v1/app_users"
        f"?or=(username.ilike.{encoded_id},email.ilike.{encoded_id})&is_active=eq.true&select=*"
    )

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.get(
                query_url,
                headers={
                    "apikey": api_key,
                    "Authorization": f"Bearer {api_key}",
                },
            )
    except Exception as exc:
        return False, None, None, f"Could not reach Supabase over HTTPS ({type(exc).__name__}: {exc})."

    if res.status_code >= 400:
        return (
            False,
            None,
            None,
            f"Supabase query failed ({res.status_code}). {res.text[:120]}",
        )

    rows = res.json()
    if not isinstance(rows, list) or not rows:
        return False, None, None, "Invalid username or password."

    matching = [
        r for r in rows
        if isinstance(r, dict)
        and (
            str(r.get("username") or "").strip().lower() == clean_id
            or str(r.get("email") or "").strip().lower() == clean_id
        )
    ]
    if not matching:
        return False, None, None, "Invalid username or password."

    row = matching[0]
    if not verify_password(password, str(row.get("password_hash", ""))):
        return False, None, None, "Invalid username or password."

    actual_role = row.get("role")
    if actual_role != expected_role:
        return (
            False,
            None,
            None,
            f"Account '{row.get('username')}' belongs to role {actual_role}, not {expected_role}.",
        )

    student_id: str | None = None
    pseudonymous_code: str | None = None
    try:
        if row.get("encrypted_student_id"):
            student_id = decrypt_aes256(str(row["encrypted_student_id"]))
        if row.get("encrypted_pseudonym"):
            pseudonymous_code = decrypt_aes256(str(row["encrypted_pseudonym"]))
    except Exception:
        return (
            False,
            None,
            None,
            "Failed to decrypt AES-256 identity attributes. Check DATA_AES256_KEY in backend .env.",
        )

    user = SessionUserSchema(
        username=str(row["username"]),
        displayName=str(row["display_name"]),
        role=expected_role,
        studentId=student_id,
        pseudonymousCode=pseudonymous_code,
    )
    try:
        token = sign_session_jwt(user)
    except RuntimeError as exc:
        return False, None, None, str(exc)
    return True, user, token, None


async def verify_active_session_user(
    jwt_user: SessionUserSchema,
) -> tuple[bool, SessionUserSchema | None, int, str | None]:
    """
    Revalidates a verified JWT user against public.app_users:
    - Fails closed (503) if Supabase is unconfigured or unreachable
    - Rejects (401) if row is missing, is_active is not True, or DB role != jwt_user.role
    - Refreshes displayName, studentId, and pseudonymousCode from DB
    """
    cfg = _get_supabase_config()
    if not cfg:
        return False, None, 503, "Authentication database is not configured."

    base_url, api_key = cfg
    username_enc = quote(jwt_user.username, safe="")
    query_url = (
        f"{base_url}/rest/v1/app_users"
        f"?username=eq.{username_enc}&select=user_id,username,display_name,role,is_active,encrypted_student_id,encrypted_pseudonym"
    )
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.get(
                query_url,
                headers={
                    "apikey": api_key,
                    "Authorization": f"Bearer {api_key}",
                },
            )
    except Exception:
        return False, None, 503, "Could not reach authentication database."

    if res.status_code >= 400:
        return False, None, 503, "Authentication database lookup failed."

    try:
        rows = res.json()
    except ValueError:
        return False, None, 503, "Authentication database returned invalid response."

    if not isinstance(rows, list) or not rows:
        return False, None, 401, "Session user account no longer exists."

    row = rows[0]
    if row.get("is_active") is not True:
        return False, None, 401, "This user account has been deactivated."

    db_role = row.get("role")
    if db_role != jwt_user.role:
        return False, None, 401, "Session role is no longer valid. Please sign in again."

    student_id: str | None = None
    pseudonymous_code: str | None = None
    try:
        if row.get("encrypted_student_id"):
            student_id = decrypt_aes256(str(row["encrypted_student_id"]))
        if row.get("encrypted_pseudonym"):
            pseudonymous_code = decrypt_aes256(str(row["encrypted_pseudonym"]))
    except Exception:
        return False, None, 503, "Failed to verify encrypted identity attributes."

    refreshed = SessionUserSchema(
        username=str(row.get("username") or jwt_user.username),
        displayName=str(row.get("display_name") or jwt_user.displayName),
        role=db_role,
        studentId=student_id,
        pseudonymousCode=pseudonymous_code,
    )
    return True, refreshed, 200, None


async def validate_session_token(
    token: str | None,
) -> tuple[bool, SessionUserSchema | None, int, str | None]:
    """
    Full session validation: verifies AUTH_JWT_SECRET, validates JWT signature/expiry,
    and checks app_users.is_active and DB role via verify_active_session_user.
    """
    try:
        _get_jwt_secret()
    except RuntimeError:
        return False, None, 503, "Configure the backend session signing secret."

    jwt_user = verify_session_jwt(token)
    if not jwt_user:
        return False, None, 401, "A valid session bearer token is required."

    return await verify_active_session_user(jwt_user)


async def verify_assessment_ownership_if_exists(assessment_id: str, username: str) -> None:
    """
    If Supabase is configured and the assessment already exists in public.assessments,
    verifies that its teacher_id belongs to the authenticated active teacher.
    Allows drafting when the assessment row has not been created in assessments yet.
    """
    cfg = _get_supabase_config()
    if not cfg:
        return
    base_url, api_key = cfg
    headers = {"apikey": api_key, "Authorization": f"Bearer {api_key}"}
    asm_enc = quote(assessment_id, safe="")
    user_enc = quote(username, safe="")
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            asm_res = await client.get(
                f"{base_url}/rest/v1/assessments?assessment_id=eq.{asm_enc}&select=assessment_id,teacher_id",
                headers=headers,
            )
            if asm_res.status_code >= 400:
                raise HTTPException(503, "Could not verify assessment ownership.")
            asm_rows = asm_res.json()
            if not isinstance(asm_rows, list) or not asm_rows:
                return
            user_res = await client.get(
                f"{base_url}/rest/v1/app_users?username=eq.{user_enc}&is_active=eq.true&select=user_id",
                headers=headers,
            )
            if user_res.status_code >= 400:
                raise HTTPException(503, "Could not verify teacher identity.")
            user_rows = user_res.json()
            if not isinstance(user_rows, list) or not user_rows:
                raise HTTPException(403, "An active teacher account is required.")
            if asm_rows[0].get("teacher_id") != user_rows[0].get("user_id"):
                raise HTTPException(403, "You do not own this assessment.")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "Could not verify assessment ownership.") from exc


async def register_user_in_supabase(
    payload: RegisterRequestSchema,
    *,
    allow_teacher: bool = False,
) -> tuple[bool, SessionUserSchema | None, str | None, str | None]:
    """
    Registers a new user in Supabase public.app_users with PBKDF2 hashing and AES-256-GCM encryption.
    Public self-registration is restricted to STUDENT accounts unless allow_teacher=True (Admin provisioned).
    Returns (ok, user, jwt_token, error).
    """
    if payload.role == "ADMIN":
        return (
            False,
            None,
            None,
            "Administrator accounts cannot be self-registered. Contact a system administrator.",
        )

    try:
        _get_jwt_secret()
    except RuntimeError as exc:
        return False, None, None, str(exc)

    if payload.role == "TEACHER" and not allow_teacher:
        return (
            False,
            None,
            None,
            "Teacher accounts cannot be self-registered. Contact a system administrator.",
        )

    if len(payload.password or "") < 8:
        return False, None, None, "Password must be at least 8 characters long."

    cfg = _get_supabase_config()
    if not cfg:
        return (
            False,
            None,
            None,
            "Supabase is not configured on the backend. Add SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY in SYSTEM/backend/.env.",
        )

    base_url, api_key = cfg
    username = payload.username.strip()
    if not username:
        return False, None, None, "Username is required."
    if username.lower() in PROTECTED_DEMO_USERNAMES:
        return False, None, None, "That reserved demonstration username cannot be registered."

    if payload.pseudonymousCode and payload.pseudonymousCode.strip():
        return (
            False,
            None,
            None,
            "Pseudonymous script codes are assigned by the system and cannot be supplied during registration.",
        )

    if payload.role == "STUDENT":
        if payload.studentId and payload.studentId.strip() and payload.studentId.strip().lower() != username.lower():
            return False, None, None, "Student ID must match your registered username."
        student_id: str | None = username
        pseudonym: str | None = None
    else:
        if payload.studentId and payload.studentId.strip():
            return False, None, None, "Student ID is only valid for student accounts."
        student_id = None
        pseudonym = None

    email = (payload.email or f"{username.lower()}@uom.lk").strip().lower()
    display_name = (payload.displayName or username).strip() or username

    password_hash = hash_password(payload.password)
    encrypted_student_id = encrypt_aes256(student_id) if student_id else None
    encrypted_pseudonym = None

    headers = {
        "apikey": api_key,
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            escaped_username = quote(_escape_ilike(username), safe="")
            escaped_email = quote(_escape_ilike(email), safe="")
            existing_res = await client.get(
                f"{base_url}/rest/v1/app_users?or=(username.ilike.{escaped_username},email.ilike.{escaped_email})&select=username,email",
                headers={"apikey": api_key, "Authorization": f"Bearer {api_key}"},
            )
            if existing_res.status_code >= 400:
                return False, None, None, "Could not verify username availability."
            existing_rows = existing_res.json()
            if isinstance(existing_rows, list) and any(
                str(r.get("username") or "").strip().lower() == username.lower()
                or str(r.get("email") or "").strip().lower() == email.lower()
                for r in existing_rows
            ):
                return False, None, None, "An account with that username or email already exists."

            res = await client.post(
                f"{base_url}/rest/v1/app_users",
                headers=headers,
                json={
                    "username": username,
                    "email": email,
                    "name": display_name,
                    "display_name": display_name,
                    "password_hash": password_hash,
                    "role": payload.role,
                    "encrypted_student_id": encrypted_student_id,
                    "encrypted_pseudonym": encrypted_pseudonym,
                    "is_active": True,
                },
            )
            if res.status_code >= 400:
                return (
                    False,
                    None,
                    None,
                    f"Could not create user in Supabase ({res.status_code}): {res.text[:140]}",
                )

            created_rows = res.json()
            user_id = created_rows[0].get("user_id") if isinstance(created_rows, list) and created_rows else None

            # Propagate subtype according to FIXED_ER.pdf
            if user_id:
                if payload.role == "TEACHER":
                    await client.post(
                        f"{base_url}/rest/v1/teachers",
                        headers={"apikey": api_key, "Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                        json={"teacher_id": user_id, "department": "Department of Computer Science & Engineering", "title_prefix": "Dr."},
                    )
                elif payload.role == "STUDENT":
                    await client.post(
                        f"{base_url}/rest/v1/students",
                        headers={"apikey": api_key, "Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                        json={"student_id": user_id, "pseudonym_code": pseudonym},
                    )
    except Exception:
        return False, None, None, "Registration service error communicating with Supabase."

    user = SessionUserSchema(
        username=username,
        displayName=display_name,
        role=payload.role,
        studentId=student_id,
        pseudonymousCode=pseudonym,
    )
    try:
        token = sign_session_jwt(user)
    except RuntimeError as exc:
        return False, None, None, str(exc)
    return True, user, token, None


async def request_password_reset(
    identifier: str,
    client_origin: str | None = None,
) -> tuple[bool, str, str | None]:
    """
    Generates a 15-minute single-use reset link and emails it to the user's registered email.
    Protects built-in demo accounts and avoids account enumeration.
    Returns (ok, message, error).
    """
    cfg = _get_supabase_config()
    if not cfg:
        return False, "", "Supabase is not configured on the backend."

    clean_id = identifier.strip().lower()
    if not clean_id:
        return False, "", "Please enter your registered email address or username."

    if clean_id in PROTECTED_DEMO_USERNAMES or clean_id in {f"{u}@uom.lk" for u in PROTECTED_DEMO_USERNAMES}:
        return (
            False,
            "",
            "Built-in demonstration accounts (dr.silva, 245001K, 245017P, admin) have fixed credentials so live demos remain consistent. Register a personal account with your email to use password recovery.",
        )

    base_url, api_key = cfg
    encoded_id = quote(_escape_ilike(clean_id), safe="")
    query_url = (
        f"{base_url}/rest/v1/app_users"
        f"?or=(username.ilike.{encoded_id},email.ilike.{encoded_id})&is_active=eq.true&select=user_id,username,email,display_name,role,password_hash"
    )

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.get(
                query_url,
                headers={"apikey": api_key, "Authorization": f"Bearer {api_key}"},
            )
    except Exception:
        return False, "", "Could not reach authentication database."

    if res.status_code >= 400:
        return False, "", "Authentication database lookup failed."

    rows = res.json()
    if not isinstance(rows, list) or not rows:
        return True, GENERIC_RESET_MESSAGE, None

    matching = [
        r for r in rows
        if isinstance(r, dict)
        and (
            str(r.get("username") or "").strip().lower() == clean_id
            or str(r.get("email") or "").strip().lower() == clean_id
        )
    ]
    if not matching:
        return True, GENERIC_RESET_MESSAGE, None

    row = matching[0]
    username = str(row.get("username") or "")
    if username.lower() in PROTECTED_DEMO_USERNAMES:
        return (
            False,
            "",
            "Built-in demonstration accounts have fixed credentials. Register a personal account with your email to use password recovery.",
        )

    row_role = str(row.get("role") or "").strip().upper()
    if row_role in ("TEACHER", "ADMIN"):
        return (
            False,
            "",
            "Teacher and Administrator accounts are managed by the System Administrator. Contact your administrator for password assistance.",
        )

    to_email = str(row.get("email") or "").strip()
    if not to_email or "@" not in to_email:
        return True, GENERIC_RESET_MESSAGE, None

    try:
        token = sign_password_reset_token(
            user_id=str(row["user_id"]),
            username=username,
            stored_password_hash=str(row.get("password_hash") or ""),
        )
    except RuntimeError as exc:
        return False, "", str(exc)

    origin = resolve_reset_base_url(client_origin)
    reset_url = f"{origin}/reset-password?token={quote(token, safe='')}"
    sent, err = await send_password_reset_email(
        to_email=to_email,
        display_name=str(row.get("display_name") or username),
        reset_url=reset_url,
    )
    if not sent:
        return False, "", err or "Could not send password recovery email."

    return True, GENERIC_RESET_MESSAGE, None


async def complete_password_reset(token: str, new_password: str) -> tuple[bool, str, str | None]:
    """
    Verifies the 15-minute single-use token (including password-hash fingerprint)
    and updates password_hash in public.app_users.
    """
    if len(new_password) < 8:
        return False, "", "New password must be at least 8 characters long."

    claims = verify_password_reset_token(token.strip())
    if not claims:
        return False, "", "This password reset link is invalid or has expired. Please request a new link."

    if claims["username"].lower() in PROTECTED_DEMO_USERNAMES:
        return False, "", "Built-in demonstration account passwords cannot be modified."

    cfg = _get_supabase_config()
    if not cfg:
        return False, "", "Supabase is not configured on the backend."
    base_url, api_key = cfg

    user_id_enc = quote(claims["user_id"], safe="")
    headers = {
        "apikey": api_key,
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            lookup = await client.get(
                f"{base_url}/rest/v1/app_users?user_id=eq.{user_id_enc}&is_active=eq.true&select=user_id,username,role,password_hash",
                headers=headers,
            )
            if lookup.status_code >= 400:
                return False, "", "Could not verify account status."
            rows = lookup.json()
            if not isinstance(rows, list) or not rows:
                return False, "", "This password reset link is invalid or has expired."

            row_role = str(rows[0].get("role") or "").strip().upper()
            if row_role in ("TEACHER", "ADMIN"):
                return (
                    False,
                    "",
                    "Teacher and Administrator passwords are managed by the System Administrator.",
                )

            current_hash = str(rows[0].get("password_hash") or "")
            if not current_hash or password_hash_fingerprint(current_hash) != claims["pwd_fp"]:
                return False, "", "This password reset link has already been used. Please request a new link if needed."

            updated_hash = hash_password(new_password)
            current_hash_enc = quote(current_hash, safe="")
            patch_res = await client.patch(
                f"{base_url}/rest/v1/app_users?user_id=eq.{user_id_enc}&is_active=eq.true&password_hash=eq.{current_hash_enc}",
                headers={**headers, "Prefer": "return=representation"},
                json={"password_hash": updated_hash},
            )
            if patch_res.status_code >= 400:
                return False, "", "Could not update password in database."
            try:
                patched_rows = patch_res.json()
            except ValueError:
                patched_rows = None
            if not isinstance(patched_rows, list) or len(patched_rows) != 1:
                return False, "", "This password reset link has already been used. Please request a new link if needed."
    except Exception:
        return False, "", "Could not reach authentication database."

    return True, "Your password has been updated. You can now log in with your new password.", None


async def list_teachers_in_supabase() -> tuple[bool, list[dict[str, object]], str | None]:
    """Lists active and inactive TEACHER accounts from public.app_users (Admin only)."""
    cfg = _get_supabase_config()
    if not cfg:
        return False, [], "Supabase is not configured on the backend."
    base_url, api_key = cfg
    query_url = (
        f"{base_url}/rest/v1/app_users"
        "?role=eq.TEACHER&select=user_id,username,email,display_name,is_active,created_at&order=created_at.asc"
    )
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.get(
                query_url,
                headers={"apikey": api_key, "Authorization": f"Bearer {api_key}"},
            )
    except Exception:
        return False, [], "Could not reach authentication database."

    if res.status_code >= 400:
        return False, [], "Could not load teacher accounts from Supabase."

    rows = res.json()
    if not isinstance(rows, list):
        return True, [], None

    teachers: list[dict[str, object]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        uname = str(row.get("username") or "").strip()
        if not uname:
            continue
        teachers.append(
            {
                "userId": str(row.get("user_id") or ""),
                "username": uname,
                "email": str(row.get("email") or ""),
                "displayName": str(row.get("display_name") or uname),
                "isActive": bool(row.get("is_active", True)),
                "isProtectedDemo": uname.lower() in PROTECTED_DEMO_USERNAMES,
                "createdAt": str(row.get("created_at") or ""),
            }
        )
    return True, teachers, None


async def provision_teacher_in_supabase(
    payload: RegisterRequestSchema,
) -> tuple[bool, SessionUserSchema | None, str | None]:
    """Admin-only Teacher account provisioning in public.app_users + public.teachers."""
    teacher_payload = payload.model_copy(update={"role": "TEACHER", "studentId": None, "pseudonymousCode": None})
    ok, user, _, err = await register_user_in_supabase(teacher_payload, allow_teacher=True)
    return ok, user, err


async def delete_teacher_in_supabase(username: str) -> tuple[bool, str | None]:
    """Admin-only Teacher account removal (cascades app_users -> teachers per FIXED_ER.pdf)."""
    clean_u = username.strip()
    if not clean_u:
        return False, "Teacher username is required."
    if clean_u.lower() in PROTECTED_DEMO_USERNAMES:
        return False, "Built-in demonstration teacher accounts cannot be removed."

    cfg = _get_supabase_config()
    if not cfg:
        return False, "Supabase is not configured on the backend."
    base_url, api_key = cfg
    headers = {"apikey": api_key, "Authorization": f"Bearer {api_key}"}

    escaped_u = quote(_escape_ilike(clean_u), safe="")
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            lookup = await client.get(
                f"{base_url}/rest/v1/app_users?username.ilike.{escaped_u}&role=eq.TEACHER&select=user_id,username,role",
                headers=headers,
            )
            if lookup.status_code >= 400:
                return False, "Could not look up teacher account."
            rows = lookup.json()
            matching = [
                r for r in (rows if isinstance(rows, list) else [])
                if isinstance(r, dict)
                and str(r.get("username") or "").strip().lower() == clean_u.lower()
                and str(r.get("role") or "").strip().upper() == "TEACHER"
            ]
            if not matching:
                return False, "Teacher account not found."
            uid_enc = quote(str(matching[0]["user_id"]), safe="")
            del_res = await client.delete(
                f"{base_url}/rest/v1/app_users?user_id=eq.{uid_enc}&role=eq.TEACHER",
                headers=headers,
            )
            if del_res.status_code >= 400:
                return False, "Could not delete teacher account from database."
    except Exception:
        return False, "Could not reach authentication database."

    return True, None

