from __future__ import annotations

from datetime import datetime, date
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Index,
)
from sqlalchemy.orm import relationship

from .database import Base


def utcnow() -> datetime:
    return datetime.utcnow()


class Company(Base):
    __tablename__ = "companies"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False)
    vat_number = Column(String(32), nullable=True, index=True)
    tax_code = Column(String(32), nullable=True)
    vat_regime = Column(String(20), nullable=False, default="quarterly")  # monthly | quarterly
    sector = Column(String(120), nullable=True)
    address = Column(String(255), nullable=True)
    obsidian_vault_path = Column(String(500), nullable=True)
    ade_status = Column(String(64), nullable=False, default="xml_import_mode")
    low_margin_threshold_pct = Column(Numeric(6, 2), nullable=False, default=Decimal("35.00"))
    target_monthly_operating_profit = Column(Numeric(14, 2), nullable=False, default=Decimal("1500.00"))
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    business_units = relationship("BusinessUnit", back_populates="company", cascade="all, delete-orphan")


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, nullable=False, index=True)
    full_name = Column(String(160), nullable=False)
    password_hash = Column(String(255), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class CompanyMembership(Base):
    __tablename__ = "company_memberships"
    __table_args__ = (UniqueConstraint("company_id", "user_id", name="uq_company_user"),)

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    role = Column(String(32), nullable=False, default="owner")  # owner | manager | accountant | staff
    permissions_json = Column(Text, nullable=False, default="{}")
    invited_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class BusinessUnit(Base):
    __tablename__ = "business_units"
    __table_args__ = (UniqueConstraint("company_id", "code", name="uq_company_unit_code"),)

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    code = Column(String(40), nullable=False)
    name = Column(String(120), nullable=False)
    unit_type = Column(String(24), nullable=False, default="store")  # store | headquarters
    category_focus = Column(String(200), nullable=True)
    color = Column(String(16), nullable=False, default="#2563EB")
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    company = relationship("Company", back_populates="business_units")


class ConsentRecord(Base):
    __tablename__ = "consent_records"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    consent_type = Column(String(64), nullable=False)  # gdpr_data_processing | ade_delegation | obsidian_sync
    granted = Column(Boolean, nullable=False, default=False)
    note = Column(Text, nullable=True)
    timestamp = Column(DateTime, nullable=False, default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    action = Column(String(80), nullable=False, index=True)
    entity_type = Column(String(64), nullable=True)
    entity_id = Column(String(64), nullable=True)
    details_json = Column(Text, nullable=False, default="{}")
    ip_address = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow, index=True)


class UploadedDocument(Base):
    __tablename__ = "uploaded_documents"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="SET NULL"), nullable=True, index=True)
    uploaded_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    filename = Column(String(255), nullable=False)
    file_ext = Column(String(24), nullable=False)
    sha256_hash = Column(String(64), nullable=False, index=True)
    file_size_bytes = Column(Integer, nullable=False, default=0)
    encrypted_path = Column(String(500), nullable=False)
    status = Column(String(32), nullable=False, default="parsed")  # parsed | needs_review | applied | duplicate | error
    summary_json = Column(Text, nullable=False, default="{}")
    missing_fields_json = Column(Text, nullable=False, default="[]")
    created_at = Column(DateTime, nullable=False, default=utcnow)


class IngestionItem(Base):
    __tablename__ = "ingestion_items"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id = Column(Integer, ForeignKey("uploaded_documents.id", ondelete="CASCADE"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="SET NULL"), nullable=True, index=True)
    item_type = Column(String(32), nullable=False)  # invoice | cost | product | cash | hours
    status = Column(String(32), nullable=False, default="pending_review")  # pending_review | duplicate | confirmed | rejected
    confidence = Column(Numeric(4, 2), nullable=False, default=Decimal("0.70"))
    ambiguity_reason = Column(Text, nullable=True)
    payload_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime, nullable=False, default=utcnow)


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (
        Index("ix_invoices_company_date", "company_id", "invoice_date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="SET NULL"), nullable=True, index=True)
    document_id = Column(Integer, ForeignKey("uploaded_documents.id", ondelete="SET NULL"), nullable=True)
    direction = Column(String(16), nullable=False, index=True)  # sale | purchase
    doc_type = Column(String(16), nullable=False, default="TD01")
    invoice_number = Column(String(80), nullable=False)
    invoice_date = Column(Date, nullable=False, index=True)
    due_date = Column(Date, nullable=True)
    counterparty_name = Column(String(200), nullable=False)
    counterparty_vat = Column(String(32), nullable=True)
    taxable_amount = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    vat_rate = Column(Numeric(5, 2), nullable=False, default=Decimal("22.00"))
    vat_amount = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    total_amount = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    vat_nature = Column(String(16), nullable=True)
    payment_status = Column(String(16), nullable=False, default="unpaid")  # unpaid | partial | paid
    paid_amount = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    paid_date = Column(Date, nullable=True)
    data_quality = Column(String(16), nullable=False, default="actual")  # actual | estimated
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    lines = relationship("InvoiceLine", back_populates="invoice", cascade="all, delete-orphan")


class InvoiceLine(Base):
    __tablename__ = "invoice_lines"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    invoice_id = Column(Integer, ForeignKey("invoices.id", ondelete="CASCADE"), nullable=False, index=True)
    description = Column(String(300), nullable=False)
    category = Column(String(100), nullable=True)
    quantity = Column(Numeric(12, 3), nullable=False, default=Decimal("1.000"))
    unit_price = Column(Numeric(14, 4), nullable=False, default=Decimal("0.0000"))
    taxable_amount = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    vat_rate = Column(Numeric(5, 2), nullable=False, default=Decimal("22.00"))
    vat_amount = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))

    invoice = relationship("Invoice", back_populates="lines")


class CostEntry(Base):
    __tablename__ = "cost_entries"
    __table_args__ = (
        Index("ix_costs_company_date", "company_id", "entry_date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="SET NULL"), nullable=True, index=True)
    document_id = Column(Integer, ForeignKey("uploaded_documents.id", ondelete="SET NULL"), nullable=True)
    invoice_id = Column(Integer, ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True)
    cost_type = Column(String(16), nullable=False, index=True)  # fixed | variable
    category = Column(String(80), nullable=False, index=True)
    description = Column(String(300), nullable=False)
    supplier = Column(String(200), nullable=True)
    entry_date = Column(Date, nullable=False, index=True)
    amount_net = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    vat_rate = Column(Numeric(5, 2), nullable=False, default=Decimal("22.00"))
    vat_amount = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    amount_gross = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    classification_source = Column(String(16), nullable=False, default="manual")  # auto | manual
    data_quality = Column(String(16), nullable=False, default="actual")
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="SET NULL"), nullable=True, index=True)
    sku = Column(String(80), nullable=True, index=True)
    name = Column(String(200), nullable=False)
    category = Column(String(100), nullable=False, default="Abbigliamento")
    purchase_cost_net = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    sale_price_net = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    vat_rate = Column(Numeric(5, 2), nullable=False, default=Decimal("22.00"))
    target_margin_pct = Column(Numeric(6, 2), nullable=False, default=Decimal("45.00"))
    stock_qty = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    units_sold = Column(Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    supplier = Column(String(200), nullable=True)
    notes = Column(Text, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class InventoryMovement(Base):
    __tablename__ = "inventory_movements"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="SET NULL"), nullable=True, index=True)
    product_id = Column(Integer, ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True)
    movement_type = Column(String(20), nullable=False)  # in | out | adjustment
    quantity = Column(Numeric(12, 2), nullable=False)
    unit_cost_net = Column(Numeric(14, 2), nullable=True)
    movement_date = Column(Date, nullable=False, default=date.today)
    reference = Column(String(160), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class CashAccount(Base):
    __tablename__ = "cash_accounts"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="SET NULL"), nullable=True, index=True)
    name = Column(String(120), nullable=False)
    account_type = Column(String(20), nullable=False, default="bank")  # bank | cash
    opening_balance = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    currency = Column(String(8), nullable=False, default="EUR")
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class CashMovement(Base):
    __tablename__ = "cash_movements"
    __table_args__ = (
        Index("ix_cash_movements_company_date", "company_id", "movement_date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    cash_account_id = Column(Integer, ForeignKey("cash_accounts.id", ondelete="SET NULL"), nullable=True, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="SET NULL"), nullable=True, index=True)
    invoice_id = Column(Integer, ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True)
    direction = Column(String(16), nullable=False)  # inflow | outflow
    movement_date = Column(Date, nullable=False, index=True)
    amount = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    category = Column(String(80), nullable=False, default="Altro")
    counterparty = Column(String(200), nullable=True)
    description = Column(String(300), nullable=True)
    is_reconciled = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class ScheduledPayment(Base):
    __tablename__ = "scheduled_payments"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="SET NULL"), nullable=True, index=True)
    invoice_id = Column(Integer, ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True)
    direction = Column(String(16), nullable=False)  # inflow | outflow
    due_date = Column(Date, nullable=False, index=True)
    amount = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    category = Column(String(80), nullable=False, default="Scadenza")
    counterparty = Column(String(200), nullable=True)
    description = Column(String(300), nullable=True)
    status = Column(String(16), nullable=False, default="pending")  # pending | paid | overdue
    created_at = Column(DateTime, nullable=False, default=utcnow)


class Employee(Base):
    __tablename__ = "employees"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="SET NULL"), nullable=True, index=True)
    full_name = Column(String(160), nullable=False)
    role_title = Column(String(120), nullable=True)
    department = Column(String(100), nullable=True)
    hourly_cost_gross = Column(Numeric(10, 2), nullable=False, default=Decimal("0.00"))
    overtime_multiplier = Column(Numeric(4, 2), nullable=False, default=Decimal("1.25"))
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class WorkHourEntry(Base):
    __tablename__ = "work_hours"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="SET NULL"), nullable=True, index=True)
    employee_id = Column(Integer, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False, index=True)
    work_date = Column(Date, nullable=False, index=True)
    ordinary_hours = Column(Numeric(8, 2), nullable=False, default=Decimal("0.00"))
    overtime_hours = Column(Numeric(8, 2), nullable=False, default=Decimal("0.00"))
    total_cost = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class AlertRecord(Base):
    __tablename__ = "alerts"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="SET NULL"), nullable=True, index=True)
    fingerprint = Column(String(120), nullable=True, index=True)
    severity = Column(String(20), nullable=False, default="warning")  # critical | warning | info | opportunity
    category = Column(String(64), nullable=False)
    title = Column(String(255), nullable=False)
    what_happened = Column(Text, nullable=False)
    supporting_data_json = Column(Text, nullable=False, default="{}")
    why_important = Column(Text, nullable=False)
    consequence = Column(Text, nullable=False)
    recommended_action = Column(Text, nullable=False)
    is_read = Column(Boolean, nullable=False, default=False)
    is_resolved = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False, default=utcnow, index=True)


class DecisionRecord(Base):
    __tablename__ = "decisions_log"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="SET NULL"), nullable=True, index=True)
    title = Column(String(220), nullable=False)
    decision_date = Column(Date, nullable=False, default=date.today)
    context = Column(Text, nullable=False)
    expected_impact = Column(Text, nullable=True)
    kpi_snapshot_json = Column(Text, nullable=False, default="{}")
    related_alert_id = Column(Integer, ForeignKey("alerts.id", ondelete="SET NULL"), nullable=True)
    obsidian_note_rel_path = Column(String(400), nullable=True)
    status = Column(String(32), nullable=False, default="active")  # active | reviewed | completed
    created_at = Column(DateTime, nullable=False, default=utcnow)


class ExternalIndicator(Base):
    __tablename__ = "external_indicators"

    id = Column(Integer, primary_key=True, index=True)
    indicator_code = Column(String(80), unique=True, nullable=False, index=True)
    title = Column(String(200), nullable=False)
    category = Column(String(40), nullable=False)  # inflation | energy | raw_materials | regulation
    value_text = Column(String(120), nullable=False)
    numeric_value = Column(Numeric(12, 4), nullable=True)
    period_label = Column(String(80), nullable=False)
    source_name = Column(String(120), nullable=False)
    source_url = Column(String(400), nullable=True)
    observed_date = Column(Date, nullable=True)
    relevance_note = Column(Text, nullable=True)
    fetched_at = Column(DateTime, nullable=False, default=utcnow)


class DailyCashRegister(Base):
    __tablename__ = "daily_cash_register"
    __table_args__ = (
        Index("ix_daily_cash_company_date", "company_id", "entry_date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="SET NULL"), nullable=True, index=True)
    entry_date = Column(Date, nullable=False, index=True)
    cash_in = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    electronic_in = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    cash_out = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    notes = Column(Text, nullable=True)
    is_estimate = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class DailyVatEntry(Base):
    __tablename__ = "daily_vat_entries"
    __table_args__ = (
        Index("ix_daily_vat_company_date", "company_id", "entry_date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="SET NULL"), nullable=True, index=True)
    entry_date = Column(Date, nullable=False, index=True)
    sales_net = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    sales_vat_rate = Column(Numeric(5, 2), nullable=False, default=Decimal("22.00"))
    sales_vat = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    purchases_net = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    purchases_vat_rate = Column(Numeric(5, 2), nullable=False, default=Decimal("22.00"))
    purchases_vat = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    notes = Column(Text, nullable=True)
    is_estimate = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class MonthlySnapshot(Base):
    __tablename__ = "monthly_snapshots"
    __table_args__ = (
        Index("ix_monthly_snap_company_ym", "company_id", "year", "month"),
    )

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    business_unit_id = Column(Integer, ForeignKey("business_units.id", ondelete="SET NULL"), nullable=True, index=True)
    year = Column(Integer, nullable=False, index=True)
    month = Column(Integer, nullable=False, index=True)
    inventory_value = Column(Numeric(14, 2), nullable=True)
    depreciation_monthly = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    tfm_monthly = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    cash_carryover = Column(Numeric(14, 2), nullable=False, default=Decimal("0.00"))
    is_estimate = Column(Boolean, nullable=False, default=False)
    notes = Column(Text, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class AdeIntegrationConfig(Base):
    __tablename__ = "ade_integration_configs"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    channel_mode = Column(String(40), nullable=False, default="xml_import_mode")  # xml_import_mode | pec_imap | watch_folder | fatture_in_cloud_api | sdicoop_direct
    auto_sync_enabled = Column(Boolean, nullable=False, default=False)
    sync_interval_hours = Column(Integer, nullable=False, default=24)
    sdi_recipient_code = Column(String(16), nullable=True)
    pec_address = Column(String(255), nullable=True)
    pec_imap_host = Column(String(255), nullable=True)
    pec_imap_port = Column(Integer, nullable=False, default=993)
    pec_username = Column(String(255), nullable=True)
    pec_password_enc = Column(Text, nullable=True)
    pec_folder = Column(String(120), nullable=False, default="INBOX")
    watch_folder_path = Column(String(500), nullable=True)
    provider_company_id = Column(String(120), nullable=True)
    provider_api_token_enc = Column(Text, nullable=True)
    delegation_registered = Column(Boolean, nullable=False, default=False)
    delegation_date = Column(Date, nullable=True)
    last_sync_at = Column(DateTime, nullable=True)
    last_sync_status = Column(String(32), nullable=False, default="never")
    last_sync_summary_json = Column(Text, nullable=False, default="{}")
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class AdeSyncLog(Base):
    __tablename__ = "ade_sync_logs"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    channel_mode = Column(String(40), nullable=False)
    trigger_source = Column(String(24), nullable=False, default="manual")  # manual | scheduler
    status = Column(String(24), nullable=False, default="ok")  # ok | partial | error
    files_scanned = Column(Integer, nullable=False, default=0)
    imported_count = Column(Integer, nullable=False, default=0)
    duplicates_count = Column(Integer, nullable=False, default=0)
    errors_json = Column(Text, nullable=False, default="[]")
    created_at = Column(DateTime, nullable=False, default=utcnow, index=True)


class NotificationConfig(Base):
    __tablename__ = "notification_configs"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    enabled = Column(Boolean, nullable=False, default=False)
    frequency = Column(String(16), nullable=False, default="weekly")  # off | weekly | monthly
    day_of_week = Column(Integer, nullable=False, default=0)  # 0=Mon..6=Sun
    day_of_month = Column(Integer, nullable=False, default=1)  # 1..28
    send_hour = Column(Integer, nullable=False, default=8)
    send_minute = Column(Integer, nullable=False, default=30)
    recipient_email = Column(String(255), nullable=True)
    recipient_phone = Column(String(40), nullable=True)
    email_enabled = Column(Boolean, nullable=False, default=True)
    smtp_host = Column(String(255), nullable=True)
    smtp_port = Column(Integer, nullable=False, default=587)
    smtp_use_ssl = Column(Boolean, nullable=False, default=False)
    smtp_username = Column(String(255), nullable=True)
    smtp_password_enc = Column(Text, nullable=True)
    smtp_from_email = Column(String(255), nullable=True)
    phone_channel = Column(String(32), nullable=False, default="whatsapp_link")  # whatsapp_link | telegram | ntfy_push | webhook | twilio_sms
    telegram_bot_token_enc = Column(Text, nullable=True)
    telegram_chat_id = Column(String(80), nullable=True)
    ntfy_topic = Column(String(160), nullable=True)
    webhook_url = Column(String(500), nullable=True)
    twilio_account_sid = Column(String(120), nullable=True)
    twilio_auth_token_enc = Column(Text, nullable=True)
    twilio_from_number = Column(String(40), nullable=True)
    include_kpi_summary = Column(Boolean, nullable=False, default=True)
    last_sent_at = Column(DateTime, nullable=True)
    next_scheduled_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class NotificationLog(Base):
    __tablename__ = "notification_logs"

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    channel = Column(String(32), nullable=False)
    recipient = Column(String(255), nullable=True)
    trigger_source = Column(String(24), nullable=False, default="manual")
    alerts_count = Column(Integer, nullable=False, default=0)
    status = Column(String(24), nullable=False, default="sent")  # sent | failed | skipped
    detail = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow, index=True)
