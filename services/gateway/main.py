
import os
import time
from queue import Queue
from threading import Thread
from uuid import UUID

import httpx
from fastapi import (
    FastAPI,
    Depends,
    HTTPException,
    Query,
)
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field

from services.auth.security import (
    get_current_user,
    get_username,
    bearer_scheme,
)


app = FastAPI(title="Flight Booking API Gateway")


FLIGHT_SERVICE_URL = os.getenv(
    "FLIGHT_SERVICE_URL",
    "http://localhost:8060"
)

TICKET_SERVICE_URL = os.getenv(
    "TICKET_SERVICE_URL",
    "http://localhost:8070"
)

BONUS_SERVICE_URL = os.getenv(
    "BONUS_SERVICE_URL",
    "http://localhost:8050"
)


# Формат задачи: (username, ticket_uid, access_token).
revert_queue = Queue()


@app.exception_handler(HTTPException)
async def http_exception_handler(request, exc):
    return JSONResponse(
        status_code=exc.status_code,
        content={"message": exc.detail}
    )


def get_access_token(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme)
):
    if credentials is None:
        raise HTTPException(
            status_code=401,
            detail="Authorization token is missing"
        )

    return credentials.credentials


def service_request(
    method: str,
    url: str,
    unavailable_message=None,
    access_token=None,
    **kwargs
):
    headers = kwargs.pop("headers", {})

    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"

    if headers:
        kwargs["headers"] = headers

    try:
        response = httpx.request(
            method,
            url,
            timeout=10.0,
            **kwargs
        )
    except httpx.RequestError:
        raise HTTPException(
            status_code=503,
            detail=unavailable_message or
                   "Внутренний сервис временно недоступен"
        )

    if response.status_code >= 400:
        try:
            error_data = response.json()
            message = error_data.get(
                "detail",
                error_data.get(
                    "message",
                    "Ошибка внутреннего сервиса"
                )
            )
        except ValueError:
            message = "Ошибка внутреннего сервиса"

        if response.status_code >= 500 and unavailable_message:
            message = unavailable_message

        raise HTTPException(
            status_code=response.status_code,
            detail=message
        )

    return response


def get_flight(flight_number: str, access_token: str):
    response = service_request(
        "GET",
        f"{FLIGHT_SERVICE_URL}/internal/flights/{flight_number}",
        access_token=access_token
    )
    return response.json()


def get_privilege(username: str, access_token: str):
    response = service_request(
        "GET",
        f"{BONUS_SERVICE_URL}/internal/privilege/{username}",
        unavailable_message="Bonus Service unavailable",
        access_token=access_token
    )
    return response.json()


def get_ticket(
    ticket_uid: str,
    username: str,
    access_token: str
):
    response = service_request(
        "GET",
        f"{TICKET_SERVICE_URL}/internal/ticket/{ticket_uid}",
        params={"username": username},
        access_token=access_token
    )
    return response.json()


def enrich_ticket(ticket: dict):
    return {
        "ticketUid": ticket["ticketUid"],
        "flightNumber": ticket["flightNumber"],
        "fromAirport": ticket["fromAirport"],
        "toAirport": ticket["toAirport"],
        "date": ticket["date"],
        "price": ticket["price"],
        "status": ticket["status"]
    }


def revert_worker():
    """
    Фоновый обработчик очереди возврата бонусов.
    При временной недоступности Bonus Service
    повторяет запрос каждые две секунды.
    """
    while True:
        username, ticket_uid, access_token = revert_queue.get()

        while True:
            try:
                service_request(
                    "POST",
                    f"{BONUS_SERVICE_URL}/internal/privilege/"
                    f"{username}/revert/{ticket_uid}",
                    unavailable_message="Bonus Service unavailable",
                    access_token=access_token
                )

                break

            except HTTPException as exc:
                if exc.status_code in (401, 403, 404, 409):
                    break

                if exc.status_code < 500 and exc.status_code != 429:
                    break

                time.sleep(2)

        revert_queue.task_done()


@app.on_event("startup")
def startup():
    worker = Thread(
        target=revert_worker,
        daemon=True,
        name="bonus-revert-worker"
    )
    worker.start()


class TicketPurchaseRequest(BaseModel):
    flight_number: str = Field(
        alias="flightNumber",
        min_length=1,
        max_length=20
    )
    price: int = Field(gt=0)
    paid_from_balance: bool = Field(alias="paidFromBalance")

    model_config = {"populate_by_name": True}


@app.get("/manage/health")
def health():
    return {"status": "OK"}


@app.get("/api/v1/flights")
def list_flights(
    page: int = Query(default=1, ge=1),
    size: int = Query(default=10, ge=1, le=100),
    payload: dict = Depends(get_current_user),
    access_token: str = Depends(get_access_token)
):
    response = service_request(
        "GET",
        f"{FLIGHT_SERVICE_URL}/internal/flights",
        params={
            "page": page - 1,
            "size": size
        },
        access_token=access_token
    )
    return response.json()


@app.get("/api/v1/privilege")
def privilege_info(
    username: str = Depends(get_username),
    access_token: str = Depends(get_access_token)
):
    return get_privilege(username, access_token)


@app.get("/api/v1/tickets")
def list_tickets(
    username: str = Depends(get_username),
    access_token: str = Depends(get_access_token)
):
    response = service_request(
        "GET",
        f"{TICKET_SERVICE_URL}/internal/tickets/{username}",
        access_token=access_token
    )

    return [
        enrich_ticket(ticket)
        for ticket in response.json()
    ]


@app.get("/api/v1/tickets/{ticket_uid}")
def ticket_info(
    ticket_uid: UUID,
    username: str = Depends(get_username),
    access_token: str = Depends(get_access_token)
):
    ticket = get_ticket(
        str(ticket_uid),
        username,
        access_token
    )
    return enrich_ticket(ticket)


@app.get("/api/v1/me")
def user_info(
    username: str = Depends(get_username),
    access_token: str = Depends(get_access_token)
):
    tickets_response = service_request(
        "GET",
        f"{TICKET_SERVICE_URL}/internal/tickets/{username}",
        access_token=access_token
    )

    tickets = [
        enrich_ticket(ticket)
        for ticket in tickets_response.json()
    ]

    try:
        privilege = get_privilege(username, access_token)

        privilege_info = {
            "balance": privilege["balance"],
            "status": privilege["status"]
        }

    except HTTPException as exc:
        if exc.status_code < 500:
            raise

        privilege_info = {}

    return {
        "tickets": tickets,
        "privilege": privilege_info
    }


@app.post("/api/v1/tickets")
def buy_ticket(
    request: TicketPurchaseRequest,
    username: str = Depends(get_username),
    access_token: str = Depends(get_access_token)
):
    # 1. Проверяем существование рейса.
    flight = get_flight(
        request.flight_number,
        access_token
    )

    # 2. Получаем бонусный счёт.
    privilege = get_privilege(
        username,
        access_token
    )

    # 3. Рассчитываем оплату.
    if request.paid_from_balance:
        paid_by_bonuses = min(
            privilege["balance"],
            request.price
        )
    else:
        paid_by_bonuses = 0

    paid_by_money = request.price - paid_by_bonuses

    # 4. Создаём билет.
    ticket_response = service_request(
        "POST",
        f"{TICKET_SERVICE_URL}/internal/tickets",
        json={
            "username": username,
            "flightNumber": request.flight_number,
            "price": request.price,
            "fromAirport": flight["fromAirport"],
            "toAirport": flight["toAirport"],
            "date": flight["date"]
        },
        access_token=access_token
    )

    ticket = ticket_response.json()
    ticket_uid = ticket["ticketUid"]

    # 5. Выполняем бонусную операцию.
    try:
        if paid_by_bonuses > 0:
            service_request(
                "POST",
                f"{BONUS_SERVICE_URL}/internal/privilege/"
                f"{username}/operations",
                unavailable_message="Bonus Service unavailable",
                json={
                    "ticketUid": ticket_uid,
                    "balanceDiff": paid_by_bonuses,
                    "operationType": "DEBIT_THE_ACCOUNT"
                },
                access_token=access_token
            )

        elif not request.paid_from_balance:
            bonus_reward = request.price // 10

            if bonus_reward > 0:
                service_request(
                    "POST",
                    f"{BONUS_SERVICE_URL}/internal/privilege/"
                    f"{username}/operations",
                    unavailable_message="Bonus Service unavailable",
                    json={
                        "ticketUid": ticket_uid,
                        "balanceDiff": bonus_reward,
                        "operationType": "FILL_IN_BALANCE"
                    },
                    access_token=access_token
                )

    except HTTPException:
        # Если бонусная операция не прошла,
        # удаляем только что созданный билет.
        try:
            service_request(
                "DELETE",
                f"{TICKET_SERVICE_URL}/internal/ticket/{ticket_uid}",
                params={"username": username},
                access_token=access_token
            )
        finally:
            raise

    # 6. Получаем обновлённый бонусный счёт.
    updated_privilege = get_privilege(
        username,
        access_token
    )

    return {
        "ticketUid": ticket_uid,
        "flightNumber": ticket["flightNumber"],
        "fromAirport": ticket["fromAirport"],
        "toAirport": ticket["toAirport"],
        "date": ticket["date"],
        "status": ticket["status"],
        "price": ticket["price"],
        "paidByMoney": paid_by_money,
        "paidByBonuses": paid_by_bonuses,
        "privilege": {
            "balance": updated_privilege["balance"],
            "status": updated_privilege["status"]
        }
    }


@app.delete("/api/v1/tickets/{ticket_uid}", status_code=204)
def cancel_ticket(
    ticket_uid: UUID,
    username: str = Depends(get_username),
    access_token: str = Depends(get_access_token)
):
    # 1. Проверяем билет.
    ticket = get_ticket(
        str(ticket_uid),
        username,
        access_token
    )

    if ticket["status"] == "CANCELED":
        raise HTTPException(
            status_code=409,
            detail="Билет уже отменён"
        )

    # 2. Сначала отменяем билет в Ticket Service.
    service_request(
        "DELETE",
        f"{TICKET_SERVICE_URL}/internal/ticket/{ticket_uid}",
        params={"username": username},
        access_token=access_token
    )

    # 3. Ставим возврат бонусов в фоновую очередь.
    revert_queue.put((
        username,
        str(ticket_uid),
        access_token
    ))

    return None
