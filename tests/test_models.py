from src.models import ParsedConstraint, PlanItem, DayPlan, Itinerary, TripState


def test_parsed_constraint_defaults():
    p = ParsedConstraint(dest="东京", days=5)
    assert p.dest == "东京"
    assert p.days == 5
    assert p.members == ["成人"]
    assert p.interests == []


def test_plan_item_requires_source():
    item = PlanItem(type="poi", name="浅草寺", source="rag:东京攻略.md")
    assert item.cost == 0
    assert item.type == "poi"


def test_itinerary_status_default():
    it = Itinerary(title="东京之旅")
    assert it.status == "ok"
    assert it.days == []


def test_trip_state_errors_default():
    state = TripState(request_id="r1", raw_query="test")
    assert state.errors == []