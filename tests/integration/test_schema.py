from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, insert, text, update
from sqlalchemy.exc import DataError, IntegrityError

from app.core.db import Base
from app.models import (
    Assignment, DispatchJob, IdempotencyRecord, Offer, Order, PaymentEvent,
    Restaurant, Rider, RiderLocation, RiderSlot, User,
)


def test_cleanup_on_database_failure(migrated, isolated_database_factory):
    observer, _ = migrated
    with pytest.raises(DataError):
        with isolated_database_factory() as (connection, _):
            schema = connection.exec_driver_sql("SELECT current_schema()").scalar_one()
            assert schema != observer.exec_driver_sql("SELECT current_schema()").scalar_one()
            connection.exec_driver_sql("SELECT 1 / 0")
    assert observer.exec_driver_sql("SELECT to_regnamespace(%s)", (schema,)).scalar_one() is None


def test_migration_roundtrip(migrated):
    connection, config = migrated
    with connection.begin_nested() as scope:
        expected = set(Base.metadata.tables) | {"alembic_version"}
        assert len(expected) == 15
        assert set(inspect(connection).get_table_names()) == expected
        command.downgrade(config, "base")
        assert inspect(connection).get_table_names() == ["alembic_version"]
        command.upgrade(config, "head")
        assert set(inspect(connection).get_table_names()) == expected
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
        scope.rollback()


@pytest.fixture
def actors(db):
    customer, restaurant, rider = uuid4(), uuid4(), uuid4()
    db.execute(insert(User), [{"id": i, "role": role} for i, role in [
        (customer, "customer"), (restaurant, "restaurant"), (rider, "rider")]])
    db.execute(insert(Restaurant), [{"id": restaurant, "lat": 12, "lng": 77}])
    db.execute(insert(Rider), [{"id": rider, "capacity": 2}])
    db.execute(insert(RiderSlot), [{"rider_id": rider, "capacity": 2, "slot_number": n}
                                  for n in (1, 2)])
    return customer, restaurant, rider


def create_order(db, actors):
    order = Order(customer_id=actors[0], restaurant_id=actors[1], total=Decimal("25.30"))
    db.add(order)
    db.flush()
    return order.id


def offer(actors, order_id, slot=1, status="ACCEPTED"):
    return dict(id=uuid4(), rider_id=actors[2], slot_number=slot, order_id=order_id,
                status=status, expires_at=datetime.now(timezone.utc) + timedelta(seconds=30))


def assignment(source):
    return dict(id=uuid4(), offer_id=source["id"], **{
        k: source[k] for k in ("order_id", "rider_id", "slot_number")
    })


@pytest.mark.parametrize("case", [
    "role", "profile_role", "capacity", "slot_limit", "slot_capacity", "coordinates",
    "status", "money", "key", "event", "job", "invalid_slot", "unlinked_reservation",
])
def test_invalid_data(db, actors, case):
    customer, restaurant, rider = actors
    order_id = create_order(db, actors)
    model, row = {
        "role": (User, dict(role="root")),
        "profile_role": (Rider, dict(id=customer, capacity=2)),
        "capacity": (Rider, dict(id=uuid4(), capacity=0)),
        "slot_limit": (RiderSlot, dict(rider_id=rider, slot_number=3, capacity=2)),
        "slot_capacity": (RiderSlot, dict(rider_id=rider, slot_number=3, capacity=3)),
        "coordinates": (RiderLocation, dict(rider_id=rider, lat=91, lng=1)),
        "status": (Order, dict(customer_id=customer, restaurant_id=restaurant, total=10, status="BAD")),
        "money": (Order, dict(customer_id=customer, restaurant_id=restaurant, total=-1)),
        "key": (IdempotencyRecord, dict(customer_id=customer, key="a", request_hash="a"*64)),
        "event": (PaymentEvent, dict(provider_event_id="a", order_id=order_id,
                                     payload_hash="a"*64, outcome="APPLIED")),
        "job": (DispatchJob, dict(order_id=order_id)),
        "invalid_slot": (Offer, offer(actors, order_id, slot=3)),
        "unlinked_reservation": (Offer, offer(actors, order_id, status="PENDING")),
    }[case]
    if case == "capacity":
        db.execute(insert(User), [{"id": row["id"], "role": "rider"}])
    if case in {"key", "event", "job"}:
        db.execute(insert(model), [row])
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(model), [row])
            db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


def test_slot_reciprocity_and_exclusivity(db, actors):
    pending = offer(actors, create_order(db, actors), status="PENDING")
    db.execute(insert(Offer), [pending])
    slot = update(RiderSlot).where(RiderSlot.rider_id == actors[2], RiderSlot.slot_number == 1)
    db.execute(slot.values(reserved_offer_id=pending["id"]))
    db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    db.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(slot.values(assignment_id=uuid4()))
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(slot.values(reserved_offer_id=None))
            db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    db.execute(update(Offer).where(Offer.id == pending["id"]).values(status="ACCEPTED"))
    active = assignment(pending)
    db.execute(insert(Assignment), [active])
    db.execute(slot.values(assignment_id=active["id"], reserved_offer_id=None))
    db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


@pytest.mark.parametrize("conflict", ["order", "slot"])
def test_unique_active_assignment(db, actors, conflict):
    first = offer(actors, create_order(db, actors))
    second = (offer(actors, first["order_id"], slot=2) if conflict == "order"
              else offer(actors, create_order(db, actors)))
    db.execute(insert(Offer), [first, second])
    active = assignment(first)
    db.execute(insert(Assignment), [active])
    db.execute(update(RiderSlot).where(RiderSlot.slot_number == 1).values(assignment_id=active["id"]))
    with pytest.raises(IntegrityError) as error:
        with db.begin_nested():
            db.execute(insert(Assignment), [assignment(second)])
    assert error.value.orig.diag.constraint_name == f"uq_active_{conflict}"


def test_money_and_timestamp(db, actors):
    order = db.get(Order, create_order(db, actors))
    assert order.total == Decimal("25.30")
    assert order.created_at.utcoffset() == timedelta(0)
