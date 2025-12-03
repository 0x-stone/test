from datetime import datetime, timedelta
from typing import Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, func
from . import models, crud
from playwright.async_api import async_playwright
from dataclasses import dataclass, field
from typing import List
import re
from .near_inference import NEARInference
from .schemas import FundraiserAuditorResponse

near_llm = NEARInference(model="openai/gpt-oss-120b")

WEIGHTS = {
    # STARTING POINT
    # Start at 5/10. This ensures a normal person isn't flagged as a scammer 
    # just because they don't have a fancy website.
    "base_score": 0.5, 
    
    # --- BONUSES (Total possible: +0.50) ---
    
    # ESSENTIAL TRUST BUILDERS
    # Verifying a social account is the #1 way to prove a human exists.
    "social_verified_bonus": 0.15,
    
    # Having a website is great, but optional for personal causes.
    # We lowered this slightly so people without websites aren't punished too hard.
    "website_match_bonus": 0.15, 
    
    # CONSISTENCY & EFFORT
    # Good updates show they are active.
    "update_quality_bonus": 0.10,
    
    # Posting unique images (not stock photos) is a great trust signal.
    "unique_update_images_bonus": 0.05,
    
    # Minor bonus for data consistency (Title matching description context).
    "title_desc_match_bonus": 0.05, 

    # --- PENALTIES ---

    # MINOR PENALTIES (Laziness / Newness)
    # Don't punish new fundraisers too hard for having no updates yet.
    "zero_updates_penalty": -0.05,
    
    # If they listed a website but it's empty, it's sloppy, but not necessarily a crime.
    "no_website_content_penalty": -0.05,

    # CRITICAL PENALTIES (Fraud Indicators - "The Safety Guardrails")
    
    # STOP SCAMS: If they steal images from Google/Others, massive penalty.
    # Drops a 5/10 base score immediately to 1/10.
    "duplicate_image_penalty": -0.40, 
    
    # RUG PULL RISK: Changing the wallet address after receiving funds is suspicious.
    "wallet_swap_penalty": -0.30,
    
    # VOLATILITY
    # Minor instability (sudden text changes)
    "instability_penalty_minor": -0.10,
    
    # Major instability (changing the core goal completely)
    "instability_penalty_major": -0.20,
}

MAX_ACCEPTABLE_GOAL_EDITS = 2
MAX_ACCEPTABLE_DESC_EDITS = 3
MAX_ACCEPTABLE_WALLET_EDITS = 1
MAX_ACCEPTABLE_TITLE_EDITS = 2

@dataclass
class TrustReport:
    score: float
    flags: List[str] = field(default_factory=list)

async def fetch_website_content(fundraiser) -> str:
    """Fetch website content with caching"""
    url = fundraiser.website_url
    if not url:
        return "No website provided."
    
    # Use cached snapshot if recent (within 7 days)
    if (fundraiser.website_snapshot and 
        fundraiser.last_website_fetch and
        datetime.utcnow() - fundraiser.last_website_fetch < timedelta(days=7)):
        return fundraiser.website_snapshot
    
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
            )
            page = await context.new_page()
            response = await page.goto(url, timeout=5000, wait_until="domcontentloaded")

            if not response or response.status >= 400:
                await browser.close()
                return "Website unreachable."
            
            text = await page.locator("body").inner_text()
            await browser.close()
            clean_text = " ".join(text.split())
            return clean_text[:2000]
    except Exception:
        return "Failed to scrape website."

def validate_social_links(socials: list) -> bool:
    """Validate social media profile links"""
    if not socials:
        return False
    
    patterns = [
        r"^https?:\/\/(www\.)?(x|twitter)\.com\/[a-zA-Z0-9_]{4,}",
        r"^https?:\/\/(www\.)?facebook\.com\/[a-zA-Z0-9.]{5,}",
        r"^https?:\/\/(www\.)?instagram\.com\/[a-zA-Z0-9_.]{3,}"
    ]
    
    for link in socials:
        link_str = str(link).strip().lower()
        if any(re.match(p, link_str) for p in patterns):
            return True
    return False

async def analyze_text_with_llm(title, desc, website_text, updates_text) -> dict:
    """Use NEAR AI to validate project consistency"""
    prompt = f"""You are a Zcash Grant Auditor. Validate this project data.

PROJECT TITLE: "{title}"
DESCRIPTION: "{desc[:1000]}"
WEBSITE SCRAPE: "{website_text[:1000]}"
UPDATES LOG: "{updates_text[:1000]}"

TASKS:
1. Check if WEBSITE SCRAPE is about the same project as DESCRIPTION. (If website is 404/empty, return FALSE).
2. Check if UPDATES LOG contains specific, human-written progress (not just "bump", "hi", or generic spam).
3. Check if TITLE and DESCRIPTION align (e.g. Title "Help Kids" matches Desc "Building a school").

RETURN JSON ONLY:
{{
    "is_website_consistent": boolean,
    "are_updates_high_quality": boolean,
    "is_title_consistent": boolean
}}
"""
    
    result = await near_llm.invoke_structured(
        messages=[{"role": "system", "content": prompt}],
        response_model=FundraiserAuditorResponse
    )
    
    return result["parsed"].model_dump()

async def compute_trust_score(session: AsyncSession, fundraiser) -> TrustReport:
    """
    Calculate comprehensive trust score with ALL checks.
    """
    score = WEIGHTS["base_score"]
    flags = []
    print("calculating trust score ...")
    print("hash image", fundraiser.image_hash)
    # ============================================================================
    # CRITICAL CHECK 1: Duplicate Main Image
    # ============================================================================
    if fundraiser.image_hash:
        dupes = await crud.check_duplicate_images(session, fundraiser.image_hash, exclude_id=fundraiser.id)
        print("duplicates", dupes)
        if dupes > 0:
            score += WEIGHTS["duplicate_image_penalty"]
            flags.append(f"CRITICAL: Image used in {dupes} other fundraiser(s)")
    
    # ============================================================================
    # CRITICAL CHECK 2: Audit Log Analysis (Wallet/Goal changes)
    # ============================================================================
    if hasattr(fundraiser, "audit_logs"):
        audit_counts = {"goal": 0, "wallet": 0, "title": 0}
        
        for log in fundraiser.audit_logs:
            if log.field_changed == "goal_amount":
                audit_counts["goal"] += 1
            elif log.field_changed == "wallet_address":
                audit_counts["wallet"] += 1
            elif log.field_changed == "title":
                audit_counts["title"] += 1
        
        # Wallet swapping (CRITICAL)
        if audit_counts["wallet"] > MAX_ACCEPTABLE_WALLET_EDITS:
            score += WEIGHTS["wallet_swap_penalty"]
            flags.append(f"CRITICAL: Wallet changed {audit_counts['wallet']} times")
        
        # Goal instability
        if audit_counts["goal"] > MAX_ACCEPTABLE_GOAL_EDITS:
            score += WEIGHTS["instability_penalty_minor"]
            flags.append(f"Penalty: Goal changed {audit_counts['goal']} times")
        
        # Title changes
        if audit_counts["title"] > MAX_ACCEPTABLE_TITLE_EDITS:
            score += WEIGHTS["instability_penalty_major"]
            flags.append(f"Warning: Title changed {audit_counts['title']} times")
    
    # ============================================================================
    # BONUS CHECK 1: Social Verification
    # ============================================================================
    if validate_social_links(fundraiser.social_links):
        score += WEIGHTS["social_verified_bonus"]
        flags.append("Verified: Valid social profiles")
    
    # ============================================================================
    # BONUS CHECK 2: Update Image Uniqueness (NEW!)
    # ============================================================================
    unique_images = await crud.get_unique_update_images_count(session, fundraiser.id)
    if unique_images >= 3:
        bonus = min(unique_images, 5) * WEIGHTS["unique_update_images_bonus"]
        score += bonus
        flags.append(f"Bonus: {unique_images} unique update images (+{bonus:.2f})")
    
    # ============================================================================
    # PENALTY CHECK 1: Missing Updates
    # ============================================================================
    updates_list = fundraiser.updates if fundraiser.updates else []
    if len(updates_list) == 0:
        score += WEIGHTS["zero_updates_penalty"]
        flags.append("Penalty: No updates posted")
    
    # ============================================================================
    # PENALTY CHECK 2: Website Issues
    # ============================================================================
    website_content = await fetch_website_content(fundraiser)
    print("content", website_content)
    if len(website_content) < 50 or "No website provided" in website_content:
        score += WEIGHTS["no_website_content_penalty"]
        flags.append("Penalty: Website unreachable or empty")
    
    # ============================================================================
    # LLM ANALYSIS (Only if score above threshold)
    # ============================================================================
    if score > -0.5:
        updates_text = "\n".join([f"Update {i+1}: {u.content}" for i, u in enumerate(updates_list)])
        
        analysis = await analyze_text_with_llm(
            title=fundraiser.title,
            desc=fundraiser.long_description or "",
            website_text=website_content,
            updates_text=updates_text
        )
        print(analysis)
        
        # Website consistency
        if analysis["is_website_consistent"]:
            score += WEIGHTS["website_match_bonus"]
            flags.append("Verified: Website matches description")
        
        # Title-description alignment
        if analysis["is_title_consistent"]:
            score += WEIGHTS["title_desc_match_bonus"]
            flags.append("Verified: Title and description consistent")
        else:
            flags.append("Warning: Title doesn't match description")
        
        # Update quality
        if analysis["are_updates_high_quality"] and len(updates_list) > 0:
            valid_updates = min(len(updates_list), 4)
            bonus = valid_updates * WEIGHTS["update_quality_bonus"]
            score += bonus
            flags.append(f"Verified: {valid_updates} quality updates (+{bonus:.2f})")
        elif len(updates_list) > 0:
            flags.append("Warning: Updates flagged as low quality")
    
    # ============================================================================
    # FINAL SCORE
    # ============================================================================
    final_score = max(0.0, min(score, 1.0))
    print(final_score, flags)
    return TrustReport(final_score, flags)

async def update_trust_score(db: AsyncSession, fundraiser_id: str) -> float:
    """
    Compute and persist trust score.
    """
    fundraiser = await crud.get_fundraiser_with_audit_logs(db, fundraiser_id)
    
    if not fundraiser:
        return 0.0
    
    trust_report = await compute_trust_score(db, fundraiser)
    trust_score = trust_report.score * 100  # Convert to 0-100 scale
    
    await db.execute(
        update(models.Fundraiser)
        .where(models.Fundraiser.id == fundraiser_id)
        .values(
            trust_score=trust_score,
            trust_score_report={"score": trust_score, "flags": trust_report.flags},
            last_score_update=datetime.utcnow(),
            activated=True
        )
    )
    await db.commit()
    
    return trust_score

async def recompute_fundraiser_amount_raised(db: AsyncSession, fundraiser_id: str) -> float:
    """Recalculate total raised from confirmed donations"""
    total_stmt = (
        select(func.coalesce(func.sum(models.Donation.amount), 0))
        .where(
            models.Donation.fundraiser_id == fundraiser_id,
            models.Donation.status == "confirmed"
        )
    )
    
    result = await db.execute(total_stmt)
    total_raised = result.scalar()
    
    update_stmt = (
        update(models.Fundraiser)
        .where(models.Fundraiser.id == fundraiser_id)
        .values(amount_raised=total_raised)
        .returning(models.Fundraiser.amount_raised)
    )
    
    update_result = await db.execute(update_stmt)
    await db.commit()
    
    return update_result.scalar_one()