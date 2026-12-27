from uuid import UUID

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, Record


class Tenant(Record, Base):
    """Организации"""

    __tablename__ = "tenants"

    name: Mapped[str]
    suspended: Mapped[bool] = mapped_column(server_default="false")


class User(Record, Base):
    """Пользователи"""

    __tablename__ = "users"

    email: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]
    is_superadmin: Mapped[bool] = mapped_column(server_default="false")


class Membership(Base):
    """Членство"""

    __tablename__ = "memberships"

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role: Mapped[str]
    blocked: Mapped[bool] = mapped_column(server_default="false")
