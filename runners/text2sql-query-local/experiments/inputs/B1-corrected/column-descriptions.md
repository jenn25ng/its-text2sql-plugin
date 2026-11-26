# 컬럼 설명

## customers

- `customer_id`: 주문별로 생성되는 고객번호. 같은 고객이어도 주문에 따라 달라질 수 있다.
- `customer_unique_id`: 고객 고유 번호. 같은 고객은 어떤 주문을 하더라도 동일한 번호로 식별된다.

- `customer_zip_code_prefix`: 고객 우편번호 앞자리.
- `customer_city`: 고객 주소에 기록된 도시 이름.
- `customer_state`: 고객 주소에 기록된 브라질 주 코드.

## orders

- `order_id`: 주문을 식별하는 번호.
- `customer_id`: 주문별로 생성되는 고객번호. 같은 고객이어도 주문에 따라 달라질 수 있다.
- `order_status`: 주문의 처리 상태를 나타내는 값이다. 상태별 정확한 발생 조건과 상태 전환 순서는 확인되지 않았다.
- `order_purchase_timestamp`: 구매가 기록된 시각. SQLite 저장형은 `TEXT`이며, 값은 `YYYY-MM-DD HH:MM:SS` 형식이다.
- `order_approved_at`: 결제가 승인된 시각. SQLite 저장형은 `TEXT`이며, 값은 `YYYY-MM-DD HH:MM:SS` 형식이다. 공통 DB에서 값이 없는 행은 NULL로 저장된다.
- `order_delivered_carrier_date`: 주문 상품이 물류사로 전달된 시각. SQLite 저장형은 `TEXT`이며, 값은 `YYYY-MM-DD HH:MM:SS` 형식이다. 값이 비어 있을 수 있다.
- `order_delivered_customer_date`: 상품이 고객에게 배송된 시각. SQLite 저장형은 `TEXT`이며, 값은 `YYYY-MM-DD HH:MM:SS` 형식이다. 값이 비어 있을 수 있다.
- `order_estimated_delivery_date`: 고객에게 안내된 예상 배송일. SQLite 저장형은 `TEXT`이며, 값은 `YYYY-MM-DD HH:MM:SS` 형식이다. 공통 DB에서 시간 부분은 모두 `00:00:00`이며, 이를 실제 자정 배송 예정 시각으로 해석하지 않는다.

## order_items

- `order_id`: 주문을 식별하는 번호.
- `order_item_id`: 주문 내 상품 항목을 구분하는 순번. 주문마다 같은 순번이 반복될 수 있다.
- `product_id`: 상품 자체를 식별하는 번호.
- `seller_id`: 상품을 판매한 판매자를 식별하는 번호.
- `shipping_limit_date`: 판매자가 상품을 물류 파트너에게 전달해야 하는 기한. SQLite 저장형은 `TEXT`이며, 값은 `YYYY-MM-DD HH:MM:SS` 형식이다.
- `price`: 주문에 포함된 상품 항목의 가격. 주문 전체 가격을 뜻하지 않는다.
- `freight_value`: 상품 항목에 배분된 배송비.

## order_payments

- `order_id`: 주문을 식별하는 번호.
- `payment_sequential`: 주문 내 결제 항목을 구분하는 순번. 주문마다 같은 순번이 반복될 수 있다.
- `payment_type`: 해당 결제 항목에서 선택한 결제 수단.
- `payment_installments`: 해당 결제 항목에서 선택한 할부 횟수.
- `payment_value`: 해당 결제 항목의 금액. 주문 전체의 결제 금액과 다를 수 있다.

## order_reviews

- `order_id`: 주문을 식별하는 번호.
- `review_id`: 리뷰를 식별하는 번호. 공통 DB에서는 같은 번호가 서로 다른 주문에 반복되며, 반복 이유는 확인되지 않았다.
- `review_score`: 만족도 설문에서 부여한 점수. 척도는 1~5점이다. 공통 DB에서는 같은 리뷰 번호에 서로 다른 점수가 기록된 사례가 없다.
- `review_comment_title`: 고객이 리뷰에 남긴 제목. 포르투갈어로 작성된다. 공통 DB에서 값이 없는 행은 NULL로 저장된다.
- `review_comment_message`: 고객이 리뷰에 남긴 본문. 포르투갈어로 작성된다. 공통 DB에서 값이 없는 행은 NULL로 저장된다.
- `review_creation_date`: 고객에게 만족도 설문이 발송된 날짜·시각. SQLite 저장형은 `TEXT`이며, 값 형식은 `YYYY-MM-DD HH:MM:SS`이다. 시간 부분이 `00:00:00`이어도 실제 발송 시각이 자정이라는 뜻인지는 확인되지 않았다.
- `review_answer_timestamp`: 고객이 만족도 설문에 응답한 시각. SQLite 저장형은 `TEXT`이며, 값 형식은 `YYYY-MM-DD HH:MM:SS`이다.

## products

- `product_id`: 상품 자체를 식별하는 번호.
- `product_category_name`: 포르투갈어 상품 카테고리명. 공통 DB에서 값이 없는 행은 NULL로 저장된다.
- `product_name_lenght`: 상품명의 문자 수. 공백 포함 여부는 확인되지 않았다. 공통 DB에서 값이 없는 행은 NULL로 저장된다.
- `product_description_lenght`: 상품 설명의 문자 수. 공백 포함 여부는 확인되지 않았다. 공통 DB에서 값이 없는 행은 NULL로 저장된다.
- `product_photos_qty`: 상품에 게시된 사진 개수. 값이 비어 있을 수 있으며, 빈 값이 사진 0개를 뜻하는지는 확인되지 않았다.
- `product_weight_g`: 상품 무게. 단위는 그램(g)이다. 공통 DB에서 값이 없는 행은 NULL로 저장된다.
- `product_length_cm`: 상품 길이. 단위는 센티미터(cm)이다. 공통 DB에서 값이 없는 행은 NULL로 저장된다.
- `product_height_cm`: 상품 높이. 단위는 센티미터(cm)이다. 공통 DB에서 값이 없는 행은 NULL로 저장된다.
- `product_width_cm`: 상품 너비. 단위는 센티미터(cm)이다. 공통 DB에서 값이 없는 행은 NULL로 저장된다.

## sellers

- `seller_id`: 판매자를 식별하는 번호.
- `seller_zip_code_prefix`: 판매자 우편번호의 앞 5자리. 공통 DB에서는 `INTEGER`로 저장되어 앞자리 0이 보존되지 않을 수 있다. 5자리로 표시할 때는 필요한 경우 왼쪽에 0을 붙인다.
- `seller_city`: 판매자가 위치한 도시 이름.
- `seller_state`: 판매자가 위치한 브라질의 주.

## product_category_name_translation

- `product_category_name`: 포르투갈어 상품 카테고리명.
- `product_category_name_english`: 상품 카테고리의 영어 번역명.
