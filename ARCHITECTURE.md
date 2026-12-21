# Architecture

## System Diagram

```mermaid
flowchart LR
    Customer --> API[FastAPI on Render]
    Restaurant --> API
    DeliveryPartner[Delivery Partner] --> API
    API --> Auth[Role-based Auth]
    API --> Orders[Order Service]
    API --> Dispatch[Dispatch Logic]
    Orders --> Store[(In-memory Store)]
    Dispatch --> Store
    Data ModelUser: id, name, phone, role (customer / restaurant / delivery), tokenRestaurant: id, name, owner_id, is_openMenuItem: id, restaurant_id, name, price, is_availableOrder: id, customer_id, restaurant_id, items, total, status, delivery_partner_idOrder status flow: placed -> accepted -> preparing -> picked_up -> delivered / cancelledKey Decisions and Trade-offsFastAPI: chosen for fast development, automatic validation and free Swagger docs at /docs.Single-file app (main.py): easy to deploy and review for this sprint, but harder to scale. Next step is splitting into routers and services.In-memory store: zero setup and fast for the demo, but data resets on restart. Next step is PostgreSQL.Token auth per role: simple to test for evaluators, but production needs hashed passwords, expiry and refresh tokens.Render deployment: free and simple, but the free tier sleeps when idle, so the first request can be slow.
