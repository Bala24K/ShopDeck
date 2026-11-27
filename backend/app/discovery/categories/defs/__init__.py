"""All category definitions. To add a category: write a CategorySpec (in a
new module or an existing one) and add it to its module's CATEGORIES list.
No migration is needed; `sync_categories` mirrors it into the database."""
from app.discovery.categories.defs import apparel, electronics, footwear, furniture

ALL_CATEGORIES = [*apparel.CATEGORIES, *electronics.CATEGORIES, *footwear.CATEGORIES, *furniture.CATEGORIES]
