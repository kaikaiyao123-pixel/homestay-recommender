"""数据模型与种子数据测试。"""

import pytest
from pydantic import ValidationError

from app.models import Feedback, Listing, UserPreference
from app.seed import DESTINATIONS, TAGS, get_listing_by_id, load_listings


def test_listing_valid_fields():
    listing = Listing(
        id=1,
        title="测试房源",
        location="测试地",
        price_per_night=300,
        rating=4.5,
        tags=["海景"],
    )
    assert listing.id == 1
    assert listing.tags == ["海景"]
    assert listing.max_guests == 2


def test_listing_rejects_invalid_price():
    with pytest.raises(ValidationError):
        Listing(id=1, title="x", location="x", price_per_night=0, rating=4.5)


def test_listing_rejects_invalid_rating():
    with pytest.raises(ValidationError):
        Listing(id=1, title="x", location="x", price_per_night=100, rating=6.0)


def test_user_preference_defaults():
    pref = UserPreference()
    assert pref.destination == ""
    assert pref.budget_min == 0
    assert pref.guests == 2
    assert pref.tags == []


def test_user_preference_rejects_invalid_budget_range():
    with pytest.raises(ValidationError, match="budget_min 不能大于 budget_max"):
        UserPreference(budget_min=800, budget_max=200)


def test_user_preference_accepts_equal_budget():
    pref = UserPreference(budget_min=500, budget_max=500)
    assert pref.budget_min == 500 and pref.budget_max == 500


def test_feedback_action_validation():
    assert Feedback.is_valid_action("favorite") is True
    assert Feedback.is_valid_action("skip") is True
    assert Feedback.is_valid_action("dislike") is True
    assert Feedback.is_valid_action("unknown") is False


def test_seed_count_and_unique_ids():
    listings = load_listings()
    assert len(listings) == 40
    ids = [item.id for item in listings]
    assert len(ids) == len(set(ids)), "房源 id 必须唯一"


def test_seed_tags_are_known():
    known = set(TAGS)
    for listing in load_listings():
        unknown = set(listing.tags) - known
        assert not unknown, f"房源 {listing.id} 含未知标签: {unknown}"


def test_seed_destinations_covered():
    locations = {item.location.split("·")[0] for item in load_listings()}
    assert locations == set(DESTINATIONS)


def test_get_listing_by_id():
    assert get_listing_by_id(1) is not None
    assert get_listing_by_id(999) is None
