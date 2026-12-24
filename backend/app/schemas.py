from datetime import datetime
from typing import Literal
from pydantic import BaseModel, Field


class CustomerInfo(BaseModel):
    name: str
    phone: str
    preferred_language: str | None = None


class AddressInfo(BaseModel):
    line1: str
    city: str
    pincode: str = Field(pattern=r"^\d{6}$")
    landmark: str | None = None


class OrderItem(BaseModel):
    sku: str
    name: str
    qty: int = Field(ge=1)


class NDREvent(BaseModel):
    ndr_id: str
    awb: str
    brand: str
    reason_code: Literal[
        "CUSTOMER_NOT_REACHABLE",
        "ADDRESS_ISSUE",
        "NOT_ORDERED",
        "REFUSED",
    ]
    courier_remark: str | None = None
    attempt_no: int = Field(ge=1)
    attempted_at: datetime
    payment_mode: Literal["COD", "PREPAID"]
    cod_amount: int = Field(ge=0)
    customer: CustomerInfo
    address: AddressInfo
    items: list[OrderItem] = Field(default_factory=list)


class ExtractedAddressUpdate(BaseModel):
    action: Literal["address_update"]
    line1: str = Field(min_length=3)
    landmark: str | None = None
    pincode: str = Field(pattern=r"^\d{6}$")
    confirmed: bool = False