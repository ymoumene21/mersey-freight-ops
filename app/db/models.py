"""Relational schema. Money is stored as integer pence, so SQLite never holds a float amount."""

from datetime import date

from sqlalchemy import CheckConstraint, ForeignKey, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Supplier(Base):
    __tablename__ = "suppliers"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    category: Mapped[str]
    contact_name: Mapped[str]
    email: Mapped[str]


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"

    id: Mapped[str] = mapped_column(primary_key=True)
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    order_date: Mapped[date]
    lines: Mapped[list["PurchaseOrderLine"]] = relationship(
        order_by="PurchaseOrderLine.id", lazy="selectin"
    )


class PurchaseOrderLine(Base):
    __tablename__ = "purchase_order_lines"
    __table_args__ = (
        UniqueConstraint("purchase_order_id", "sku"),
        CheckConstraint("quantity > 0"),
        CheckConstraint("unit_price_pence >= 0"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    purchase_order_id: Mapped[str] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    sku: Mapped[str]
    description: Mapped[str]
    quantity: Mapped[int]
    unit_price_pence: Mapped[int]


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (CheckConstraint("status IN ('received', 'approved', 'paid', 'credited')"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    supplier_reference: Mapped[str]
    # Deliberately not a foreign key: this is what the supplier wrote on the invoice, and
    # detecting references that do not resolve is one of the checks.
    po_reference: Mapped[str | None]
    invoice_date: Mapped[date]
    status: Mapped[str]
    supplier_note: Mapped[str | None]
    lines: Mapped[list["InvoiceLine"]] = relationship(order_by="InvoiceLine.id", lazy="selectin")


class InvoiceLine(Base):
    __tablename__ = "invoice_lines"
    __table_args__ = (
        UniqueConstraint("invoice_id", "sku"),
        CheckConstraint("quantity > 0"),
        CheckConstraint("unit_price_pence >= 0"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[str] = mapped_column(ForeignKey("invoices.id"), index=True)
    sku: Mapped[str]
    description: Mapped[str]
    quantity: Mapped[int]
    unit_price_pence: Mapped[int]


class Delivery(Base):
    __tablename__ = "deliveries"

    id: Mapped[str] = mapped_column(primary_key=True)
    purchase_order_id: Mapped[str] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    promised_date: Mapped[date]
    delivered_date: Mapped[date | None]
