-- schema.sql
-- Target schema for the ETL pipeline. It is the schema from the Retail Sales
-- Database project (sql/02_create_tables.sql) with two changes so the
-- pipeline can run it repeatedly:
--   * CREATE TABLE IF NOT EXISTS, and no DROP TABLE statements
--   * indexes are declared inside CREATE TABLE instead of separate CREATE INDEX
-- Table names, column names, types, keys, check constraints and index names
-- are otherwise identical. Requires MySQL 8.0.16+ (CHECK enforcement).

CREATE TABLE IF NOT EXISTS customers (
    customer_id        INT UNSIGNED  NOT NULL AUTO_INCREMENT,
    first_name         VARCHAR(50)   NOT NULL,
    last_name          VARCHAR(50)   NOT NULL,
    email              VARCHAR(120)  NOT NULL,
    city               VARCHAR(60)   NOT NULL,
    registration_date  DATE          NOT NULL DEFAULT (CURRENT_DATE),

    CONSTRAINT pk_customers PRIMARY KEY (customer_id),
    CONSTRAINT uq_customers_email UNIQUE (email),
    CONSTRAINT chk_customers_email_format CHECK (email LIKE '%_@_%.__%'),
    CONSTRAINT chk_customers_first_name_not_blank CHECK (CHAR_LENGTH(TRIM(first_name)) > 0),
    CONSTRAINT chk_customers_last_name_not_blank CHECK (CHAR_LENGTH(TRIM(last_name)) > 0),
    CONSTRAINT chk_customers_city_not_blank CHECK (CHAR_LENGTH(TRIM(city)) > 0),
    INDEX idx_customers_city (city),
    INDEX idx_customers_registration_date (registration_date)
) ENGINE = InnoDB;

CREATE TABLE IF NOT EXISTS products (
    product_id      INT UNSIGNED   NOT NULL AUTO_INCREMENT,
    product_name    VARCHAR(100)   NOT NULL,
    category        VARCHAR(50)    NOT NULL,
    price           DECIMAL(10, 2) NOT NULL,
    stock_quantity  INT UNSIGNED   NOT NULL DEFAULT 0,

    CONSTRAINT pk_products PRIMARY KEY (product_id),
    CONSTRAINT uq_products_product_name UNIQUE (product_name),
    CONSTRAINT chk_products_price_positive CHECK (price > 0),
    CONSTRAINT chk_products_name_not_blank CHECK (CHAR_LENGTH(TRIM(product_name)) > 0),
    CONSTRAINT chk_products_category_not_blank CHECK (CHAR_LENGTH(TRIM(category)) > 0),
    INDEX idx_products_category (category)
) ENGINE = InnoDB;

CREATE TABLE IF NOT EXISTS orders (
    order_id      INT UNSIGNED NOT NULL AUTO_INCREMENT,
    customer_id   INT UNSIGNED NOT NULL,
    order_date    DATE         NOT NULL DEFAULT (CURRENT_DATE),
    order_status  VARCHAR(20)  NOT NULL DEFAULT 'Pending',

    CONSTRAINT pk_orders PRIMARY KEY (order_id),
    CONSTRAINT chk_orders_status
        CHECK (order_status IN ('Pending', 'Shipped', 'Completed', 'Cancelled', 'Returned')),
    CONSTRAINT fk_orders_customer
        FOREIGN KEY (customer_id) REFERENCES customers (customer_id)
        ON DELETE RESTRICT
        ON UPDATE CASCADE,
    INDEX idx_orders_customer_id (customer_id),
    INDEX idx_orders_order_date (order_date),
    INDEX idx_orders_status (order_status)
) ENGINE = InnoDB;

CREATE TABLE IF NOT EXISTS order_details (
    order_detail_id  INT UNSIGNED   NOT NULL AUTO_INCREMENT,
    order_id         INT UNSIGNED   NOT NULL,
    product_id       INT UNSIGNED   NOT NULL,
    quantity         INT UNSIGNED   NOT NULL DEFAULT 1,
    unit_price       DECIMAL(10, 2) NOT NULL,

    CONSTRAINT pk_order_details PRIMARY KEY (order_detail_id),
    CONSTRAINT uq_order_details_order_product UNIQUE (order_id, product_id),
    CONSTRAINT chk_order_details_quantity CHECK (quantity > 0),
    CONSTRAINT chk_order_details_unit_price CHECK (unit_price > 0),
    CONSTRAINT fk_order_details_order
        FOREIGN KEY (order_id) REFERENCES orders (order_id)
        ON DELETE CASCADE
        ON UPDATE CASCADE,
    CONSTRAINT fk_order_details_product
        FOREIGN KEY (product_id) REFERENCES products (product_id)
        ON DELETE RESTRICT
        ON UPDATE CASCADE,
    INDEX idx_order_details_product_id (product_id)
) ENGINE = InnoDB;
