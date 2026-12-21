from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, StrictInt, StrictStr

from order_fulfillment.domain.catalog import Bundle, BundleComponent, Category, Dimensions, Product, Variant
from order_fulfillment.services.catalog import CatalogService

router = APIRouter(tags=["catalog"])


def get_catalog_service(request: Request) -> CatalogService:
    service: CatalogService = request.app.state.services.catalog
    return service


Service = Annotated[CatalogService, Depends(get_catalog_service)]


class CategoryIn(BaseModel):
    code: StrictStr
    name: StrictStr
    parent_code: StrictStr | None = None


class CategoryOut(BaseModel):
    code: str
    name: str
    parent_code: str | None

    @classmethod
    def of(cls, category: Category) -> CategoryOut:
        return cls(code=category.code, name=category.name, parent_code=category.parent_code)


class CategoryDetailOut(CategoryOut):
    path: list[str]


class ProductIn(BaseModel):
    code: StrictStr
    name: StrictStr
    category_code: StrictStr
    attribute_names: list[StrictStr] = []


class DimensionsModel(BaseModel):
    length_mm: StrictInt
    width_mm: StrictInt
    height_mm: StrictInt


class VariantIn(BaseModel):
    sku: StrictStr
    attributes: dict[StrictStr, StrictStr] = {}
    weight_grams: StrictInt
    dimensions: DimensionsModel


class VariantOut(BaseModel):
    sku: str
    product_code: str
    attributes: dict[str, str]
    weight_grams: int
    dimensions: DimensionsModel
    active: bool

    @classmethod
    def of(cls, variant: Variant) -> VariantOut:
        dimensions = variant.dimensions
        return cls(
            sku=variant.sku,
            product_code=variant.product_code,
            attributes=dict(variant.attributes),
            weight_grams=variant.weight_grams,
            dimensions=DimensionsModel(
                length_mm=dimensions.length_mm, width_mm=dimensions.width_mm, height_mm=dimensions.height_mm
            ),
            active=variant.active,
        )


class ProductOut(BaseModel):
    code: str
    name: str
    category_code: str
    attribute_names: list[str]
    variants: list[VariantOut]

    @classmethod
    def of(cls, product: Product, variants: list[Variant]) -> ProductOut:
        return cls(
            code=product.code,
            name=product.name,
            category_code=product.category_code,
            attribute_names=list(product.attribute_names),
            variants=[VariantOut.of(variant) for variant in variants],
        )


class QuantityModel(BaseModel):
    sku: StrictStr
    quantity: StrictInt


class BundleIn(BaseModel):
    sku: StrictStr
    name: StrictStr
    category_code: StrictStr
    components: list[QuantityModel]


class BundleComponentsIn(BaseModel):
    components: list[QuantityModel]


class BundleOut(BaseModel):
    sku: str
    name: str
    category_code: str
    active: bool
    components: list[QuantityModel]

    @classmethod
    def of(cls, bundle: Bundle) -> BundleOut:
        return cls(
            sku=bundle.sku,
            name=bundle.name,
            category_code=bundle.category_code,
            active=bundle.active,
            components=[QuantityModel(sku=c.sku, quantity=c.quantity) for c in bundle.components],
        )


class BundleDetailOut(BundleOut):
    sellable: bool
    contents: list[QuantityModel]


class DiscontinuationOut(BaseModel):
    sku: str
    kind: str
    affected_bundles: list[str]


class ItemsIn(BaseModel):
    items: list[QuantityModel]


class ItemsOut(BaseModel):
    items: list[QuantityModel]


def _components(models: list[QuantityModel]) -> list[BundleComponent]:
    return [BundleComponent(model.sku, model.quantity) for model in models]


def _bundle_detail(service: CatalogService, bundle: Bundle) -> BundleDetailOut:
    return BundleDetailOut(
        **BundleOut.of(bundle).model_dump(),
        sellable=service.is_sellable(bundle.sku),
        contents=[QuantityModel(sku=sku, quantity=q) for sku, q in service.contents(bundle.sku).items()],
    )


@router.post("/categories", status_code=status.HTTP_201_CREATED)
def add_category(body: CategoryIn, service: Service) -> CategoryOut:
    return CategoryOut.of(service.add_category(body.code, body.name, body.parent_code))


@router.get("/categories")
def list_categories(service: Service) -> list[CategoryOut]:
    return [CategoryOut.of(category) for category in service.list_categories()]


@router.get("/categories/{code}")
def get_category(code: str, service: Service) -> CategoryDetailOut:
    path = service.category_path(code)
    return CategoryDetailOut(**CategoryOut.of(path[-1]).model_dump(), path=[category.code for category in path])


@router.post("/products", status_code=status.HTTP_201_CREATED)
def add_product(body: ProductIn, service: Service) -> ProductOut:
    product = service.add_product(body.code, body.name, body.category_code, body.attribute_names)
    return ProductOut.of(product, [])


@router.get("/products/{code}")
def get_product(code: str, service: Service) -> ProductOut:
    return ProductOut.of(service.get_product(code), service.variants_of(code))


@router.post("/products/{code}/variants", status_code=status.HTTP_201_CREATED)
def add_variant(code: str, body: VariantIn, service: Service) -> VariantOut:
    dimensions = Dimensions(body.dimensions.length_mm, body.dimensions.width_mm, body.dimensions.height_mm)
    return VariantOut.of(service.add_variant(code, body.sku, body.attributes, body.weight_grams, dimensions))


@router.get("/variants/{sku}")
def get_variant(sku: str, service: Service) -> VariantOut:
    return VariantOut.of(service.get_variant(sku))


@router.post("/bundles", status_code=status.HTTP_201_CREATED)
def define_bundle(body: BundleIn, service: Service) -> BundleDetailOut:
    bundle = service.define_bundle(body.sku, body.name, body.category_code, _components(body.components))
    return _bundle_detail(service, bundle)


@router.get("/bundles/{sku}")
def get_bundle(sku: str, service: Service) -> BundleDetailOut:
    return _bundle_detail(service, service.get_bundle(sku))


@router.put("/bundles/{sku}/components")
def change_bundle_components(sku: str, body: BundleComponentsIn, service: Service) -> BundleDetailOut:
    return _bundle_detail(service, service.change_bundle_components(sku, _components(body.components)))


@router.post("/items/{sku}/discontinue")
def discontinue_item(sku: str, service: Service) -> DiscontinuationOut:
    result = service.discontinue(sku)
    return DiscontinuationOut(
        sku=result.item.sku, kind=result.item.kind.value, affected_bundles=list(result.affected_bundles)
    )


@router.post("/items/explode")
def explode_items(body: ItemsIn, service: Service) -> ItemsOut:
    exploded = service.explode([(item.sku, item.quantity) for item in body.items])
    return ItemsOut(items=[QuantityModel(sku=sku, quantity=quantity) for sku, quantity in exploded.items()])
