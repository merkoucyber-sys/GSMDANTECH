from abc import ABC, abstractmethod
from dataclasses import dataclass


class SupplierAdapterUnavailable(Exception):
    pass


@dataclass(frozen=True)
class SupplierOrderRequest:
    product_code: str
    quantity: int
    client_reference: str


@dataclass(frozen=True)
class SupplierOrderResult:
    provider_reference: str
    status: str
    message: str = ""


class SupplierAdapter(ABC):
    @abstractmethod
    def submit_order(self, supplier, order):
        raise NotImplementedError

    @abstractmethod
    def check_order(self, supplier, provider_reference):
        raise NotImplementedError


class SupplierAdapterRegistry:
    def __init__(self):
        self._adapters = {}

    def register(self, integration_type, adapter_class):
        self._adapters[integration_type] = adapter_class

    def for_supplier(self, supplier):
        if not supplier.is_active:
            raise SupplierAdapterUnavailable("This supplier is inactive.")
        adapter_class = self._adapters.get(supplier.integration_type)
        if adapter_class is None:
            raise SupplierAdapterUnavailable(
                f"No {supplier.get_integration_type_display()} adapter is configured yet."
            )
        return adapter_class()


supplier_adapters = SupplierAdapterRegistry()
