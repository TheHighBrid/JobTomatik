from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.database import get_db
from app.models.answer_policy import (
    ApplicantAnswerPolicy,
    AnswerPolicyMode,
    AnswerPolicyProvenance,
    AnswerPolicyScope,
)
from app.models.user import User
from app.schemas.answer_policy import (
    AnswerPolicyBulkResult,
    AnswerPolicyBulkUpsert,
    AnswerPolicyCatalogItem,
    AnswerPolicyCreate,
    AnswerPolicyOut,
    AnswerPolicyReadinessReport,
    AnswerPolicyUpdate,
)
from app.services.answer_policy import (
    MIN_AUTOFILL_CONFIDENCE,
    QUESTION_CATALOG,
    clean_fallback_answers,
    encrypt_policy_fallbacks,
    encrypt_policy_value,
    get_catalog_item,
    serialize_policy,
)
from app.services.answer_policy_readiness import build_answer_policy_readiness

router = APIRouter(prefix="/profile/answer-policies", tags=["answer-policies"])


def _naive_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _metadata_for_policy(canonical_key: str, match_phrases: List[str]) -> tuple[str, str]:
    catalog_item = get_catalog_item(canonical_key)
    if catalog_item:
        return catalog_item["category"], catalog_item["sensitivity"]
    if canonical_key.startswith("custom.") and any(phrase.strip() for phrase in match_phrases):
        return "custom", "standard"
    raise HTTPException(
        status_code=400,
        detail="Unknown canonical key. Custom policies must use a custom.* key and include match phrases.",
    )


def _validate_policy_payload(
    *,
    mode: str,
    answer_value: str | None,
    answer_label: str | None,
    scope: str,
    scope_value: str,
    allow_autofill: bool,
    confirmed: bool,
    provenance: str,
    confidence: float,
    expires_at: Optional[datetime],
) -> None:
    if scope != AnswerPolicyScope.global_scope.value and not scope_value.strip():
        raise HTTPException(status_code=400, detail="Platform and company policies require a scope value.")

    if mode in {AnswerPolicyMode.answer.value, AnswerPolicyMode.decline.value}:
        if not (answer_value or answer_label):
            raise HTTPException(status_code=400, detail="Answer and decline policies require an answer value or label.")

    if allow_autofill and mode not in {AnswerPolicyMode.answer.value, AnswerPolicyMode.decline.value}:
        raise HTTPException(status_code=400, detail="Only answer or decline policies can be authorized for autofill.")

    if allow_autofill and not confirmed:
        raise HTTPException(status_code=400, detail="Autofill requires explicit user confirmation.")

    if allow_autofill and confidence < MIN_AUTOFILL_CONFIDENCE:
        raise HTTPException(
            status_code=400,
            detail=f"Autofill requires confidence of at least {MIN_AUTOFILL_CONFIDENCE:.2f}.",
        )

    if allow_autofill and provenance == AnswerPolicyProvenance.unknown.value:
        raise HTTPException(status_code=400, detail="Autofill requires known answer provenance.")

    expiry = _naive_utc(expires_at)
    if expiry is not None and expiry <= datetime.utcnow() and (allow_autofill or confirmed):
        raise HTTPException(status_code=400, detail="An expired policy cannot be confirmed or authorized.")


def _consent_metadata(
    *,
    confirmed: bool,
    allow_autofill: bool,
    provenance: str,
    confidence: float,
    previous: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if not confirmed:
        return {}
    return {
        **dict(previous or {}),
        "confirmation_method": "authenticated_answer_policy_api",
        "autofill_authorized": bool(allow_autofill),
        "provenance_reviewed": provenance,
        "confidence_reviewed": float(confidence),
        "recorded_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
    }


def _policy_out(policy: ApplicantAnswerPolicy) -> AnswerPolicyOut:
    return AnswerPolicyOut(**serialize_policy(policy))


@router.get("/catalog", response_model=List[AnswerPolicyCatalogItem])
async def get_answer_policy_catalog(current_user: User = Depends(get_current_user)):
    del current_user
    return [AnswerPolicyCatalogItem(**item) for item in QUESTION_CATALOG]


@router.get("/readiness", response_model=AnswerPolicyReadinessReport)
async def get_answer_policy_readiness(
    country_code: str = Query("CA", min_length=2, max_length=12),
    platform: str = Query("", max_length=50),
    target_url: str = Query("", max_length=2000),
    company: str = Query("", max_length=255),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return AnswerPolicyReadinessReport(
        **build_answer_policy_readiness(
            db,
            current_user,
            country_code=country_code,
            platform=platform,
            target_url=target_url,
            company=company,
        )
    )


@router.get("", response_model=List[AnswerPolicyOut])
async def list_answer_policies(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    policies = (
        db.query(ApplicantAnswerPolicy)
        .filter(ApplicantAnswerPolicy.user_id == current_user.id)
        .order_by(ApplicantAnswerPolicy.category, ApplicantAnswerPolicy.canonical_key)
        .all()
    )
    return [_policy_out(policy) for policy in policies]


@router.post("", response_model=AnswerPolicyOut, status_code=201)
async def create_answer_policy(
    data: AnswerPolicyCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    match_phrases = [phrase.strip() for phrase in data.match_phrases if phrase.strip()]
    fallback_answers = clean_fallback_answers(data.fallback_answers)
    category, sensitivity = _metadata_for_policy(data.canonical_key, match_phrases)
    mode = data.mode.value
    scope = data.scope.value
    scope_value = data.scope_value.strip().lower()
    provenance = data.provenance.value

    _validate_policy_payload(
        mode=mode,
        answer_value=data.answer_value,
        answer_label=data.answer_label,
        scope=scope,
        scope_value=scope_value,
        allow_autofill=data.allow_autofill,
        confirmed=data.confirmed,
        provenance=provenance,
        confidence=data.confidence,
        expires_at=data.expires_at,
    )

    policy = ApplicantAnswerPolicy(
        user_id=current_user.id,
        canonical_key=data.canonical_key,
        category=category,
        sensitivity=sensitivity,
        mode=mode,
        encrypted_value=encrypt_policy_value(data.answer_value),
        encrypted_label=encrypt_policy_value(data.answer_label),
        encrypted_fallbacks=encrypt_policy_fallbacks(fallback_answers),
        match_phrases=match_phrases,
        scope=scope,
        scope_value=scope_value,
        allow_autofill=data.allow_autofill,
        is_active=data.is_active,
        confirmed_at=datetime.utcnow() if data.confirmed else None,
        provenance=provenance,
        confidence=data.confidence,
        source_metadata=dict(data.source_metadata or {}),
        expires_at=data.expires_at,
        locale=data.locale,
        aliases=data.aliases,
        source_fact_ids=data.source_fact_ids,
        consent_metadata=_consent_metadata(
            confirmed=data.confirmed,
            allow_autofill=data.allow_autofill,
            provenance=provenance,
            confidence=data.confidence,
        ),
    )
    db.add(policy)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="An answer policy already exists for this question and scope.",
        )
    db.refresh(policy)
    return _policy_out(policy)


@router.patch("/{policy_id}", response_model=AnswerPolicyOut)
async def update_answer_policy(
    policy_id: int,
    data: AnswerPolicyUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    policy = (
        db.query(ApplicantAnswerPolicy)
        .filter(
            ApplicantAnswerPolicy.id == policy_id,
            ApplicantAnswerPolicy.user_id == current_user.id,
        )
        .first()
    )
    if not policy:
        raise HTTPException(status_code=404, detail="Answer policy not found")

    updates = data.model_dump(exclude_unset=True)
    material_fields = {
        "answer_value",
        "answer_label",
        "fallback_answers",
        "match_phrases",
        "mode",
        "scope",
        "scope_value",
        "provenance",
        "confidence",
        "source_metadata",
        "expires_at",
        "locale",
        "aliases",
        "source_fact_ids",
    }
    material_changed = any(field in updates for field in material_fields)

    if "answer_value" in updates:
        policy.encrypted_value = encrypt_policy_value(updates.pop("answer_value"))
    if "answer_label" in updates:
        policy.encrypted_label = encrypt_policy_value(updates.pop("answer_label"))
    if "fallback_answers" in updates:
        policy.encrypted_fallbacks = encrypt_policy_fallbacks(updates.pop("fallback_answers"))
    if "match_phrases" in updates:
        policy.match_phrases = [
            phrase.strip() for phrase in updates.pop("match_phrases") if phrase.strip()
        ]
    if "mode" in updates:
        policy.mode = updates.pop("mode").value
    if "scope" in updates:
        policy.scope = updates.pop("scope").value
    if "scope_value" in updates:
        policy.scope_value = updates.pop("scope_value").strip().lower()
    if "provenance" in updates:
        policy.provenance = updates.pop("provenance").value
    if "source_metadata" in updates:
        policy.source_metadata = dict(updates.pop("source_metadata") or {})
    if "locale" in updates:
        policy.locale = updates.pop("locale")
    if "aliases" in updates:
        policy.aliases = updates.pop("aliases")
    if "source_fact_ids" in updates:
        policy.source_fact_ids = updates.pop("source_fact_ids")
    if "expires_at" in updates:
        policy.expires_at = updates.pop("expires_at")

    confirmed = updates.pop("confirmed", None)
    allow_autofill_was_set = "allow_autofill" in updates

    for field, value in updates.items():
        setattr(policy, field, value)

    if material_changed and confirmed is not True:
        policy.confirmed_at = None
        policy.allow_autofill = False
        policy.consent_metadata = {}
    elif confirmed is True:
        policy.confirmed_at = datetime.utcnow()
        policy.consent_metadata = _consent_metadata(
            confirmed=True,
            allow_autofill=bool(policy.allow_autofill),
            provenance=policy.provenance,
            confidence=float(policy.confidence),
            previous=policy.consent_metadata,
        )
    elif confirmed is False:
        policy.confirmed_at = None
        policy.allow_autofill = False
        policy.consent_metadata = {}
    elif allow_autofill_was_set and policy.confirmed_at:
        policy.consent_metadata = _consent_metadata(
            confirmed=True,
            allow_autofill=bool(policy.allow_autofill),
            provenance=policy.provenance,
            confidence=float(policy.confidence),
            previous=policy.consent_metadata,
        )

    serialized = serialize_policy(policy)
    _validate_policy_payload(
        mode=policy.mode,
        answer_value=serialized.get("answer_value"),
        answer_label=serialized.get("answer_label"),
        scope=policy.scope,
        scope_value=policy.scope_value or "",
        allow_autofill=bool(policy.allow_autofill),
        confirmed=bool(policy.confirmed_at),
        provenance=policy.provenance,
        confidence=float(policy.confidence),
        expires_at=policy.expires_at,
    )

    policy.version = (policy.version or 1) + 1
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="An answer policy already exists for this question and scope.",
        )
    db.refresh(policy)
    return _policy_out(policy)


@router.post("/bulk", response_model=AnswerPolicyBulkResult)
async def bulk_upsert_answer_policies(
    data: AnswerPolicyBulkUpsert,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Create or replace a reviewed policy pack in one transaction."""
    created = 0
    updated = 0
    saved: List[ApplicantAnswerPolicy] = []
    request_keys = set()

    for item in data.items:
        match_phrases = [phrase.strip() for phrase in item.match_phrases if phrase.strip()]
        fallback_answers = clean_fallback_answers(item.fallback_answers)
        category, sensitivity = _metadata_for_policy(item.canonical_key, match_phrases)
        mode = item.mode.value
        scope = item.scope.value
        scope_value = item.scope_value.strip().lower()
        provenance = item.provenance.value
        unique_key = (item.canonical_key, scope, scope_value)
        if unique_key in request_keys:
            raise HTTPException(
                status_code=400,
                detail=f"Duplicate policy in bulk request: {item.canonical_key}",
            )
        request_keys.add(unique_key)

        _validate_policy_payload(
            mode=mode,
            answer_value=item.answer_value,
            answer_label=item.answer_label,
            scope=scope,
            scope_value=scope_value,
            allow_autofill=item.allow_autofill,
            confirmed=item.confirmed,
            provenance=provenance,
            confidence=item.confidence,
            expires_at=item.expires_at,
        )

        policy = (
            db.query(ApplicantAnswerPolicy)
            .filter(
                ApplicantAnswerPolicy.user_id == current_user.id,
                ApplicantAnswerPolicy.canonical_key == item.canonical_key,
                ApplicantAnswerPolicy.scope == scope,
                ApplicantAnswerPolicy.scope_value == scope_value,
            )
            .first()
        )
        if policy:
            updated += 1
            policy.category = category
            policy.sensitivity = sensitivity
            policy.mode = mode
            policy.encrypted_value = encrypt_policy_value(item.answer_value)
            policy.encrypted_label = encrypt_policy_value(item.answer_label)
            policy.encrypted_fallbacks = encrypt_policy_fallbacks(fallback_answers)
            policy.match_phrases = match_phrases
            policy.allow_autofill = item.allow_autofill
            policy.is_active = item.is_active
            policy.confirmed_at = datetime.utcnow() if item.confirmed else None
            policy.provenance = provenance
            policy.confidence = item.confidence
            policy.source_metadata = dict(item.source_metadata or {})
            policy.expires_at = item.expires_at
            policy.locale = item.locale
            policy.aliases = item.aliases
            policy.source_fact_ids = item.source_fact_ids
            policy.consent_metadata = _consent_metadata(
                confirmed=item.confirmed,
                allow_autofill=item.allow_autofill,
                provenance=provenance,
                confidence=item.confidence,
            )
            policy.version = (policy.version or 1) + 1
        else:
            created += 1
            policy = ApplicantAnswerPolicy(
            user_id=current_user.id,
            canonical_key=item.canonical_key,
            category=category,
            sensitivity=sensitivity,
            mode=mode,
            encrypted_value=encrypt_policy_value(item.answer_value),
            encrypted_label=encrypt_policy_value(item.answer_label),
            encrypted_fallbacks=encrypt_policy_fallbacks(fallback_answers),
            match_phrases=match_phrases,
            scope=scope,
            scope_value=scope_value,
            allow_autofill=item.allow_autofill,
            is_active=item.is_active,
            confirmed_at=datetime.utcnow() if item.confirmed else None,
            provenance=provenance,
            confidence=item.confidence,
            source_metadata=dict(item.source_metadata or {}),
            expires_at=item.expires_at,
            locale=item.locale,
            aliases=item.aliases,
            source_fact_ids=item.source_fact_ids,
            consent_metadata=_consent_metadata(
                confirmed=item.confirmed,
                allow_autofill=item.allow_autofill,
                provenance=provenance,
                confidence=item.confidence,
            ),
        )
        db.add(policy)
        saved.append(policy)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="One or more answer policies conflict with an existing scope.",
        )

    for policy in saved:
        db.refresh(policy)
    return AnswerPolicyBulkResult(
        policies=[_policy_out(policy) for policy in saved],
        created=created,
        updated=updated,
    )


@router.post("/{policy_id}/confirm", response_model=AnswerPolicyOut)
async def confirm_answer_policy(
    policy_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    policy = (
        db.query(ApplicantAnswerPolicy)
        .filter(
            ApplicantAnswerPolicy.id == policy_id,
            ApplicantAnswerPolicy.user_id == current_user.id,
        )
        .first()
    )
    if not policy:
        raise HTTPException(status_code=404, detail="Answer policy not found")

    serialized = serialize_policy(policy)
    if policy.mode in {AnswerPolicyMode.answer.value, AnswerPolicyMode.decline.value} and not (
        serialized.get("answer_value") or serialized.get("answer_label")
    ):
        raise HTTPException(status_code=400, detail="Add an answer before confirming this policy.")

    _validate_policy_payload(
        mode=policy.mode,
        answer_value=serialized.get("answer_value"),
        answer_label=serialized.get("answer_label"),
        scope=policy.scope,
        scope_value=policy.scope_value or "",
        allow_autofill=bool(policy.allow_autofill),
        confirmed=True,
        provenance=policy.provenance,
        confidence=float(policy.confidence),
        expires_at=policy.expires_at,
    )
    policy.confirmed_at = datetime.utcnow()
    policy.consent_metadata = _consent_metadata(
        confirmed=True,
        allow_autofill=bool(policy.allow_autofill),
        provenance=policy.provenance,
        confidence=float(policy.confidence),
        previous=policy.consent_metadata,
    )
    policy.version = (policy.version or 1) + 1
    db.commit()
    db.refresh(policy)
    return _policy_out(policy)


@router.delete("/{policy_id}", status_code=204)
async def delete_answer_policy(
    policy_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    policy = (
        db.query(ApplicantAnswerPolicy)
        .filter(
            ApplicantAnswerPolicy.id == policy_id,
            ApplicantAnswerPolicy.user_id == current_user.id,
        )
        .first()
    )
    if not policy:
        raise HTTPException(status_code=404, detail="Answer policy not found")
    db.delete(policy)
    db.commit()
    return Response(status_code=204)
