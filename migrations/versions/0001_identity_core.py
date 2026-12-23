"""Create the TomatoLive identity and domain schema."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_identity_core"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('users',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("role IN ('customer','restaurant','rider','admin')"),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'role')
    )
    op.create_table('restaurants',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('role', sa.String(length=16), sa.Computed("'restaurant'", ), nullable=False),
        sa.Column('lat', sa.Float(), nullable=False),
        sa.Column('lng', sa.Float(), nullable=False),
        sa.CheckConstraint('lat BETWEEN -90 AND 90 AND lng BETWEEN -180 AND 180'),
        sa.ForeignKeyConstraint(['id', 'role'], ['users.id', 'users.role'], ),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_table('riders',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('role', sa.String(length=16), sa.Computed("'rider'", ), nullable=False),
        sa.Column('capacity', sa.Integer(), nullable=False),
        sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.CheckConstraint('capacity > 0'),
        sa.ForeignKeyConstraint(['id', 'role'], ['users.id', 'users.role'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'capacity')
    )
    op.create_table('orders',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('customer_id', sa.Uuid(), nullable=False),
        sa.Column('customer_role', sa.String(length=16), sa.Computed("'customer'", ), nullable=False),
        sa.Column('restaurant_id', sa.Uuid(), nullable=False),
        sa.Column('status', sa.String(length=16), server_default='PLACED', nullable=False),
        sa.Column('total', sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column('delivery_lat', sa.Float(), nullable=True),
        sa.Column('delivery_lng', sa.Float(), nullable=True),
        sa.Column('version', sa.Integer(), server_default='1', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("status IN ('PLACED','ACCEPTED','READY','PICKED_UP','DELIVERED','CANCELLED')"),
        sa.CheckConstraint("total > 0 AND total <> 'NaN'"),
        sa.CheckConstraint('(delivery_lat IS NULL) = (delivery_lng IS NULL)'),
        sa.CheckConstraint('delivery_lat BETWEEN -90 AND 90 AND delivery_lng BETWEEN -180 AND 180'),
        sa.CheckConstraint('version > 0'),
        sa.ForeignKeyConstraint(['customer_id', 'customer_role'], ['users.id', 'users.role'], ),
        sa.ForeignKeyConstraint(['restaurant_id'], ['restaurants.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('customer_id', 'id')
    )
    op.create_index('ix_orders_customer_created', 'orders', ['customer_id', 'created_at'], unique=False)
    op.create_index('ix_orders_restaurant_status', 'orders', ['restaurant_id', 'status'], unique=False)
    op.create_index('ix_orders_status_created', 'orders', ['status', 'created_at'], unique=False)
    op.create_table('rider_locations',
        sa.Column('rider_id', sa.Uuid(), nullable=False),
        sa.Column('lat', sa.Float(), nullable=False),
        sa.Column('lng', sa.Float(), nullable=False),
        sa.Column('observed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('received_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('version', sa.BigInteger(), server_default='1', nullable=False),
        sa.CheckConstraint('lat BETWEEN -90 AND 90 AND lng BETWEEN -180 AND 180'),
        sa.CheckConstraint('version > 0'),
        sa.ForeignKeyConstraint(['rider_id'], ['riders.id'], ),
        sa.PrimaryKeyConstraint('rider_id')
    )
    op.create_index('ix_location_received', 'rider_locations', ['received_at'], unique=False)
    op.create_table('rider_slots',
        sa.Column('rider_id', sa.Uuid(), nullable=False),
        sa.Column('slot_number', sa.Integer(), nullable=False),
        sa.Column('capacity', sa.Integer(), nullable=False),
        sa.Column('reserved_offer_id', sa.Uuid(), nullable=True),
        sa.Column('assignment_id', sa.Uuid(), nullable=True),
        sa.CheckConstraint('reserved_offer_id IS NULL OR assignment_id IS NULL'),
        sa.CheckConstraint('slot_number BETWEEN 1 AND capacity'),
        sa.ForeignKeyConstraint(['rider_id', 'capacity'], ['riders.id', 'riders.capacity'], ),
        sa.PrimaryKeyConstraint('rider_id', 'slot_number'),
        sa.UniqueConstraint('rider_id', 'slot_number', 'assignment_id'),
        sa.UniqueConstraint('rider_id', 'slot_number', 'reserved_offer_id')
    )
    op.create_table('dispatch_jobs',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('order_id', sa.Uuid(), nullable=False),
        sa.Column('state', sa.String(length=24), server_default='QUEUED', nullable=False),
        sa.Column('available_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
        sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True),
        sa.Column('lease_token', sa.Uuid(), nullable=True),
        sa.Column('last_error', sa.String(length=512), nullable=True),
        sa.CheckConstraint("(state = 'CLAIMED') = (lease_token IS NOT NULL)"),
        sa.CheckConstraint("state IN ('QUEUED','CLAIMED','WAITING_OFFER','RETRY','COMPLETED','CANCELLED')"),
        sa.CheckConstraint('(lease_until IS NULL) = (lease_token IS NULL)'),
        sa.CheckConstraint('attempts >= 0'),
        sa.ForeignKeyConstraint(['order_id'], ['orders.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('order_id')
    )
    op.create_index('ix_jobs_due', 'dispatch_jobs', ['state', 'available_at'], unique=False)
    op.create_index('ix_jobs_lease', 'dispatch_jobs', ['lease_until'], unique=False, postgresql_where=sa.text("state = 'CLAIMED'"))
    op.create_table('idempotency_records',
        sa.Column('customer_id', sa.Uuid(), nullable=False),
        sa.Column('key', sa.String(length=255), nullable=False),
        sa.Column('request_hash', sa.String(length=64), nullable=False),
        sa.Column('order_id', sa.Uuid(), nullable=True),
        sa.Column('response_status', sa.Integer(), nullable=True),
        sa.Column('response_body', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('length(key) > 0 AND length(request_hash) = 64'),
        sa.CheckConstraint('response_status BETWEEN 100 AND 599'),
        sa.ForeignKeyConstraint(['customer_id', 'order_id'], ['orders.customer_id', 'orders.id'], ),
        sa.ForeignKeyConstraint(['customer_id'], ['users.id'], ),
        sa.PrimaryKeyConstraint('customer_id', 'key')
    )
    op.create_table('offers',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('order_id', sa.Uuid(), nullable=False),
        sa.Column('rider_id', sa.Uuid(), nullable=False),
        sa.Column('slot_number', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('offered_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('live_id', sa.Uuid(), sa.Computed("CASE WHEN status = 'PENDING' THEN id END", ), nullable=True),
        sa.CheckConstraint("status IN ('PENDING','ACCEPTED','EXPIRED','CANCELLED')"),
        sa.CheckConstraint('expires_at > offered_at'),
        sa.ForeignKeyConstraint(['order_id'], ['orders.id'], ),
        sa.ForeignKeyConstraint(['rider_id', 'slot_number', 'live_id'], ['rider_slots.rider_id', 'rider_slots.slot_number', 'rider_slots.reserved_offer_id'], initially='DEFERRED', deferrable=True),
        sa.ForeignKeyConstraint(['rider_id', 'slot_number'], ['rider_slots.rider_id', 'rider_slots.slot_number'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'order_id', 'rider_id', 'slot_number'),
        sa.UniqueConstraint('rider_id', 'slot_number', 'live_id')
    )
    op.create_index('ix_offer_history', 'offers', ['order_id', 'offered_at'], unique=False)
    op.create_index('ix_offer_poll', 'offers', ['rider_id', 'status', 'expires_at'], unique=False)
    op.create_index('uq_pending_order', 'offers', ['order_id'], unique=True, postgresql_where=sa.text("status = 'PENDING'"))
    op.create_index('uq_pending_slot', 'offers', ['rider_id', 'slot_number'], unique=True, postgresql_where=sa.text("status = 'PENDING'"))
    op.create_table('order_events',
        sa.Column('order_id', sa.Uuid(), nullable=False),
        sa.Column('sequence', sa.BigInteger(), nullable=False),
        sa.Column('type', sa.String(length=64), nullable=False),
        sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('sequence > 0'),
        sa.ForeignKeyConstraint(['order_id'], ['orders.id'], ),
        sa.PrimaryKeyConstraint('order_id', 'sequence')
    )
    op.create_table('payment_events',
        sa.Column('provider_event_id', sa.String(length=255), nullable=False),
        sa.Column('order_id', sa.Uuid(), nullable=False),
        sa.Column('payload_hash', sa.String(length=64), nullable=False),
        sa.Column('outcome', sa.String(length=24), nullable=False),
        sa.Column('received_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("outcome IN ('APPLIED','REJECTED')"),
        sa.CheckConstraint('length(provider_event_id) > 0 AND length(payload_hash) = 64'),
        sa.ForeignKeyConstraint(['order_id'], ['orders.id'], ),
        sa.PrimaryKeyConstraint('provider_event_id')
    )
    op.create_index(op.f('ix_payment_events_order_id'), 'payment_events', ['order_id'], unique=False)
    op.create_table('payments',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('order_id', sa.Uuid(), nullable=False),
        sa.Column('amount', sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('paid_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("amount > 0 AND amount <> 'NaN'"),
        sa.CheckConstraint("status IN ('PENDING','SUCCEEDED','REFUND_PENDING','REFUNDED')"),
        sa.ForeignKeyConstraint(['order_id'], ['orders.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('order_id')
    )
    op.create_table('assignments',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('order_id', sa.Uuid(), nullable=False),
        sa.Column('rider_id', sa.Uuid(), nullable=False),
        sa.Column('slot_number', sa.Integer(), nullable=False),
        sa.Column('offer_id', sa.Uuid(), nullable=False),
        sa.Column('assigned_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('released_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('live_id', sa.Uuid(), sa.Computed('CASE WHEN released_at IS NULL THEN id END', ), nullable=True),
        sa.CheckConstraint('released_at >= assigned_at'),
        sa.ForeignKeyConstraint(['offer_id', 'order_id', 'rider_id', 'slot_number'], ['offers.id', 'offers.order_id', 'offers.rider_id', 'offers.slot_number'], ),
        sa.ForeignKeyConstraint(['order_id'], ['orders.id'], ),
        sa.ForeignKeyConstraint(['rider_id', 'slot_number', 'live_id'], ['rider_slots.rider_id', 'rider_slots.slot_number', 'rider_slots.assignment_id'], initially='DEFERRED', deferrable=True),
        sa.ForeignKeyConstraint(['rider_id', 'slot_number'], ['rider_slots.rider_id', 'rider_slots.slot_number'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('offer_id'),
        sa.UniqueConstraint('rider_id', 'slot_number', 'live_id')
    )
    op.create_index('uq_active_order', 'assignments', ['order_id'], unique=True, postgresql_where=sa.text('released_at IS NULL'))
    op.create_index('uq_active_slot', 'assignments', ['rider_id', 'slot_number'], unique=True, postgresql_where=sa.text('released_at IS NULL'))
    op.create_foreign_key('fk_slot_active_assignment', 'rider_slots', 'assignments', ['rider_id', 'slot_number', 'assignment_id'], ['rider_id', 'slot_number', 'live_id'], initially='DEFERRED', deferrable=True)
    op.create_foreign_key('fk_slot_pending_offer', 'rider_slots', 'offers', ['rider_id', 'slot_number', 'reserved_offer_id'], ['rider_id', 'slot_number', 'live_id'], initially='DEFERRED', deferrable=True)


def downgrade():
    op.drop_constraint('fk_slot_active_assignment', 'rider_slots', type_='foreignkey')
    op.drop_constraint('fk_slot_pending_offer', 'rider_slots', type_='foreignkey')
    op.drop_table('assignments')
    op.drop_table('payments')
    op.drop_table('payment_events')
    op.drop_table('order_events')
    op.drop_table('offers')
    op.drop_table('idempotency_records')
    op.drop_table('dispatch_jobs')
    op.drop_table('rider_slots')
    op.drop_table('rider_locations')
    op.drop_table('orders')
    op.drop_table('riders')
    op.drop_table('restaurants')
    op.drop_table('users')
