import asyncio
import random
import uuid
from sqlalchemy.ext.asyncio import AsyncSession
from .database import get_db
from . import crud, schemas

# -------------------------------------------------------
# Data Pools
# -------------------------------------------------------

CATEGORIES = [
    "Education", "Health", "Food Aid", "Clean Water", "Crypto Adoption",
    "Shelter", "Child Support", "Medical Bills", "Animal Welfare"
]

COUNTRIES = [
    "Nigeria", "Kenya", "Ghana", "South Africa", "Uganda", "Tanzania",
    "Zambia", "Rwanda", "Ethiopia", "Cameroon"
]

TAGS = [
    "poverty", "children", "school", "medical", "africa", "charity",
    "covid", "food", "homeless", "water", "women", "tech"
]

IMAGES = [
    "https://picsum.photos/400?1",
    "https://picsum.photos/400?2",
    "https://picsum.photos/400?3",
    "https://picsum.photos/400?4",
]

SHORT_DESCRIPTIONS = [
    "Supporting communities with essential aid.",
    "Helping children access basic needs.",
    "Building a stronger future for vulnerable families.",
    "Providing life-changing resources and support."
]

UPDATE_SENTENCES = [
    "We distributed supplies to 50+ families.",
    "Community engagement sessions were held successfully.",
    "New partnerships are underway to expand the project.",
    "Funds were allocated transparently and publicly.",
    "Local volunteers have joined the initiative."
]

DESCRIPTION_TEMPLATES = [
    "Our project focuses on improving {category} in {country}. We aim to support communities with sustainable solutions.",
    "This fundraiser seeks to transform {category_lower} efforts with transparent impact and community-driven action.",
    "We are raising funds to advance {category_lower} initiatives for vulnerable groups across {country}.",
    "Our mission is to empower local communities through improved {category_lower} programs designed for long-term growth."
]

# -------------------------------------------------------
# Helper Generators
# -------------------------------------------------------

def random_tags():
    if random.random() < 0.25:   # 25% have no tags → lower trust relevance
        return []
    return random.sample(TAGS, random.randint(1, 4))

def generate_high_trust(category, country):
    """Fundraisers with full data."""
    category_lower = category.lower()
    long_desc = random.choice(DESCRIPTION_TEMPLATES).format(
        category=category, category_lower=category_lower, country=country
    ) + " " + " ".join(random.choice(UPDATE_SENTENCES) for _ in range(4))

    return {
        "website_url": f"https://{category_lower}{random.randint(100,999)}.org",
        "social_links": [
            f"https://twitter.com/{category_lower}{random.randint(1000,9999)}"
        ],
        "image_url": random.choice(IMAGES),
        "short_description": random.choice(SHORT_DESCRIPTIONS),
        "long_description": long_desc,
        "tags": random_tags()
    }

def generate_low_trust():
    """Fundraisers missing many fields."""
    return {
        "website_url": None if random.random() < 0.9 else None,
        "social_links": None,
        "image_url": None,
        "short_description": "Help us." if random.random() < 0.7 else None,
        "long_description": "",
        "tags": []
    }

def generate_medium_trust(category, country):
    """Fundraisers missing some fields."""
    return {
        "website_url": None if random.random() < 0.5 else f"https://{category.lower()}.org",
        "social_links": None if random.random() < 0.5 else [f"https://twitter.com/{category.lower()}"],
        "image_url": random.choice(IMAGES) if random.random() < 0.6 else None,
        "short_description": random.choice(SHORT_DESCRIPTIONS),
        "long_description": (
            " ".join(random.choice(UPDATE_SENTENCES) for _ in range(1))
            if random.random() < 0.4 else
            random.choice(DESCRIPTION_TEMPLATES).format(
                category=category, category_lower=category.lower(), country=country
            )
        ),
        "tags": random_tags()
    }

# -------------------------------------------------------
# Main Fundraiser Generator
# -------------------------------------------------------

def generate_fundraiser_data():
    category = random.choice(CATEGORIES)
    country = random.choice(COUNTRIES)

    # choose trust profile
    profile_type = random.choices(
        ["high", "medium", "low"],
        weights=[0.35, 0.45, 0.20],  # 20% are low trust
        k=1
    )[0]

    if profile_type == "high":
        extra = generate_high_trust(category, country)
    elif profile_type == "medium":
        extra = generate_medium_trust(category, country)
    else:
        extra = generate_low_trust()

    return schemas.FundraiserCreate(
        display_name=f"{category} Project {random.randint(100,999)}",
        preferred_chain="near",
        preferred_token="near",
        wallet_address="u1v9fc2y7sgzhpauk2h4fjlfyz7y6dpr5gnua0vzu4s7exnfwfvrg02dwmzj8ppt6gl8sqvhrk6tgck4ytxkw3dl6v66l5203wqvtawqh2ql0nqlmyl05uypn52yamyz03tndxe3s09sfx0ut0y6g6qptcrgkefmt9dsfv3lskls423yv7",
        country=country,
        title=f"{category} Initiative in {country}",
        goal_amount=random.uniform(2000, 60000),
        **extra
    )

def generate_update_data():
    return schemas.UpdateCreate(
        content=random.choice(UPDATE_SENTENCES),
        image_url=random.choice(IMAGES)
    )

# -------------------------------------------------------
# Seeder Logic
# -------------------------------------------------------

async def seed():
    async for db in get_db():
        print("\n🌱 Seeding 30 fundraisers...\n")

        for _ in range(30):
            fund_data = generate_fundraiser_data()
            fundraiser = await crud.create_fundraiser(
                db=db,
                user_id=str(uuid.uuid4()),
                data=fund_data
            )
            print(f"✔ Created: {fundraiser.title}")

            # high/medium trust → more updates
            if random.random() < 0.7:
                for _ in range(random.randint(1, 3)):
                    upd = generate_update_data()
                    await crud.add_update(db, fundraiser.id, upd)
                print("   → Added updates")

        print("\n🎉 Done seeding!\n")

# -------------------------------------------------------
# Entry Point
# -------------------------------------------------------

if __name__ == "__main__":
    asyncio.run(seed()) 
