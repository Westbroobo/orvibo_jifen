from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy import bindparam, func, select, text

from . import auth
from .adjustments import commit_preview, create_preview, month_at
from .config import get_settings
from .db import get_db, lock_state, now_utc
from .delivery import retry_delivery
from .directory import employee_views, resolve_selection
from .models import Balance, Batch, Delivery, Employee, Ledger, MessageRecall, SystemState
from .presets import router as presets_router
from .score_ledgers import router as score_ledgers_router
from .authorization import router as authorization_router
from .permissions import history_visible, can_operate_batch, function_permissions, require_permission, require_manager, is_manager
from .recall import batch_summaries, can_recall, recall_deadline, recall_summary, request_recall
from .schemas import AdjustmentRequest, CommitRequest, RoleRequest, Selection, SyncScheduleRequest
from .sync_schedule import first_sync_at, schedule_view
from .table_sync.api import router as table_sync_router

settings = get_settings()


@asynccontextmanager
async def lifespan(app):
    settings.validate_runtime()
    yield


app = FastAPI(title="ORVIBO_员工积分系统", version="1.0.0", lifespan=lifespan)
app.include_router(auth.router)
app.include_router(presets_router)
app.include_router(score_ledgers_router)
app.include_router(authorization_router)
app.include_router(table_sync_router)


@app.middleware("http")
async def headers(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/api/health")
def health(db=Depends(get_db)):
    if not db.get(SystemState, 1):
        raise HTTPException(503, "数据库尚未初始化，请手动执行 database/schema.sql")
    return {"ok": True}


@app.get("/api/public-config")
def public_config():
    return {"demo_mode": settings.demo_mode, "configured": bool(settings.feishu_app_id)}


@app.get("/api/directory")
def directory(user=Depends(auth.system_user), db=Depends(get_db)):
    from .models import Department
    state = db.get(SystemState, 1)
    return {"people": employee_views(db),
            "departments": [{"id": d.id, "name": d.name, "parent_id": d.parent_id,
                             "path_ids": d.path_ids, "path_names": d.path_names}
                            for d in db.scalars(select(Department).where(Department.active.is_(True)))],
            "last_sync_at": state.last_sync_at.isoformat() + "Z" if state.last_sync_at else None,
            "last_sync_error": state.last_sync_error, "sync_requested": state.sync_requested,
            "events_connected_at": state.events_connected_at.isoformat() + "Z" if state.events_connected_at else None}


@app.get("/api/people")
def people(q: str = "", include_unavailable: bool = False, user=Depends(auth.system_user), db=Depends(get_db)):
    return [p for p in employee_views(db) if q.strip().casefold() in p["name"].casefold()
            and (include_unavailable and is_manager(user) or p["status"] == "active")]


@app.post("/api/ranges/resolve")
def resolve(selection: Selection, user=Depends(auth.system_user), db=Depends(get_db)):
    return resolve_selection(db, selection)


@app.get("/api/balances")
def balances(user=Depends(auth.operator), db=Depends(get_db)):
    month = month_at(now_utc())
    rows = db.scalars(select(Balance).where(Balance.month == month)).all()
    return {"month": month, "totals": {b.employee_id: b.total for b in rows},
            "versions": {b.employee_id: b.version for b in rows}}


@app.post("/api/adjustments/preview")
def preview(body: AdjustmentRequest, user=Depends(auth.operator), db=Depends(get_db)):
    result = create_preview(db, user.id, body, settings)
    db.commit()
    return result


@app.post("/api/adjustments", status_code=201)
def confirm(body: CommitRequest, user=Depends(auth.operator), db=Depends(get_db)):
    batch = commit_preview(db, user.id, body.preview_token, body.idempotency_key, settings)
    db.commit()
    return {"id": batch.id, "message_count": batch.snapshot["message_count"]}


def accessible_batch(db, batch_id, user):
    batch = db.get(Batch, batch_id)
    if not batch or not history_visible(user, batch):
        raise HTTPException(404, "操作记录不存在")
    return batch


def history_people(db, batch_ids):
    # Preserve snapshot order and names, including people whose directory record is gone.
    if db.get_bind().dialect.name == "sqlite":
        people_source = """
            SELECT b.id AS batch_id, p.key AS position, json_extract(p.value, '$.person.id') AS person_id,
                   json_extract(p.value, '$.person.name') AS name, json_extract(p.value, '$.person.avatar_url') AS avatar
            FROM orvibo_jifen_batches b JOIN json_each(b.snapshot, '$.rows') p
            WHERE b.id IN :ids"""
    else:
        people_source = """
            SELECT b.id AS batch_id, p.position, p.person_id COLLATE utf8mb4_unicode_ci AS person_id,
                   p.name, p.avatar
            FROM orvibo_jifen_batches b JOIN JSON_TABLE(b.snapshot, '$.rows[*]' COLUMNS (
                position FOR ORDINALITY, person_id VARCHAR(36) PATH '$.person.id',
                name TEXT PATH '$.person.name', avatar TEXT PATH '$.person.avatar_url'
            )) p ON TRUE WHERE b.id IN :ids"""
    query = text(f"""
        SELECT p.batch_id, p.position, p.person_id, p.name,
               COALESCE(NULLIF(e.avatar_url, ''), p.avatar, '') AS avatar_url
        FROM ({people_source}) p LEFT JOIN orvibo_jifen_employees e ON e.id = p.person_id
    """).bindparams(bindparam("ids", expanding=True))
    grouped = {id_: [] for id_ in batch_ids}
    for row in db.execute(query, {"ids": batch_ids}):
        grouped[row.batch_id].append((row.position, {"id": row.person_id, "name": row.name, "avatar_url": row.avatar_url}))
    return {id_: [person for _, person in sorted(rows, key=lambda pair: pair[0])] for id_, rows in grouped.items()}


@app.get("/api/adjustments")
def history(page: int = Query(1, ge=1), user=Depends(auth.permission("history.read")), db=Depends(get_db)):
    statement = select(Batch.id)
    if user.role != "owner" and user.history_scope != "all":
        statement = statement.where(Batch.operator_id == user.id)
    total = db.scalar(select(func.count()).select_from(statement.subquery()))
    # Sort only IDs: including large JSON snapshots can exhaust MySQL's sort buffer.
    batch_ids = db.scalars(statement.order_by(Batch.created_at.desc(), Batch.id).offset((page - 1) * 20).limit(20)).all()
    if not batch_ids:
        return {"items": [], "total": total, "page": page}
    headers = select(Batch.id, Batch.operator_id, Batch.month, Batch.delta, Batch.reason, Batch.created_at,
                     Batch.snapshot["operator_name"].as_string().label("operator_name"),
                     Batch.snapshot["message_count"].as_integer().label("message_count"), Employee.avatar_url
                     ).outerjoin(Employee, Employee.id == Batch.operator_id).where(Batch.id.in_(batch_ids))
    batches = {row.id: row for row in db.execute(headers)}
    people_by_batch = history_people(db, batch_ids)
    result = []
    when = now_utc()
    summaries = batch_summaries(db, batch_ids, when)
    granted = set(function_permissions(db, user))
    for batch_id in batch_ids:
        batch = batches[batch_id]
        summary = summaries[batch_id]
        people = people_by_batch[batch_id]
        result.append({"id": batch.id, "month": batch.month, "delta": batch.delta, "reason": batch.reason,
                       "created_at": batch.created_at.isoformat() + "Z", "operator_name": batch.operator_name,
                       "operator_avatar_url": batch.avatar_url or "",
                       "people": people, "names": [person["name"] for person in people],
                       "message_count": batch.message_count, "statuses": summary["delivery_statuses"],
                       "recall_statuses": summary["statuses"], "recall_available": summary["available"],
                       "cancelled_scores": summary["cancelled_scores"],
                       "can_recall": can_operate_batch(db, user, batch, "history.recall", granted=granted),
                       "can_retry": can_operate_batch(db, user, batch, "history.retry", granted=granted)})
    return {"items": result, "total": total, "page": page}


@app.get("/api/adjustments/{batch_id}")
def batch_detail(batch_id: str, page: int = Query(1, ge=1),
                 delivery_status: Literal["all", "failed", "review", "pending", "sending", "sent"] = "all",
                 user=Depends(auth.permission("history.read")), db=Depends(get_db)):
    batch = accessible_batch(db, batch_id, user)
    base = select(Delivery, Ledger.employee_id, MessageRecall).join(Ledger, Delivery.ledger_id == Ledger.id).outerjoin(
        MessageRecall, MessageRecall.delivery_id == Delivery.id).where(Ledger.batch_id == batch.id)
    when = now_utc()
    summary = recall_summary(db, batch.id, when)
    counts = summary["delivery_statuses"]
    total = sum(counts.values()) if delivery_status == "all" else counts.get(delivery_status, 0)
    if delivery_status != "all":
        base = base.where(Delivery.status == delivery_status)
    page = min(page, max(1, (total + 99) // 100))
    rows = []
    granted = set(function_permissions(db, user))
    allow_recall = can_operate_batch(db, user, batch, "history.recall", granted=granted)
    allow_retry = can_operate_batch(db, user, batch, "history.retry", granted=granted)
    for delivery, person_id, recall in db.execute(base.order_by(Delivery.recipient_name, Delivery.id).offset((page - 1) * 100).limit(100)):
        rows.append({"id": delivery.id, "person_id": person_id, "recipient_name": delivery.recipient_name,
                     "status": delivery.status, "attempts": delivery.attempts, "message_id": delivery.message_id,
                     "sent_at": delivery.sent_at.isoformat() + "Z" if delivery.sent_at else None,
                     "last_error": delivery.last_error,
                     "recall_status": recall.status if recall else None,
                     "recall_error": recall.last_error if recall else None,
                     "recalled_at": recall.recalled_at.isoformat() + "Z" if recall and recall.recalled_at else None,
                     "recall_deadline": recall_deadline(delivery).isoformat() + "Z" if recall_deadline(delivery) else None,
                     "can_recall": allow_recall and can_recall(delivery, recall, when)})
    return {"id": batch.id, "snapshot": batch.snapshot, "created_at": batch.created_at.isoformat() + "Z",
            "deliveries": rows, "statuses": counts, "total": total, "page": page, "delivery_status": delivery_status,
            "recall_statuses": summary["statuses"], "recall_available": summary["available"],
            "cancelled_scores": summary["cancelled_scores"], "scores": summary["scores"],
            "can_recall": allow_recall, "can_retry": allow_retry}


@app.post("/api/adjustments/{batch_id}/recall", status_code=202)
def recall_batch(batch_id: str, user=Depends(auth.permission("history.recall")), db=Depends(get_db)):
    result = request_recall(db, user.id, batch_id=batch_id)
    db.commit()
    return result


@app.post("/api/deliveries/{delivery_id}/recall", status_code=202)
def recall_delivery(delivery_id: str, user=Depends(auth.permission("history.recall")), db=Depends(get_db)):
    result = request_recall(db, user.id, delivery_id=delivery_id)
    db.commit()
    return result


@app.post("/api/deliveries/{delivery_id}/retry")
def retry(delivery_id: str, user=Depends(auth.permission("history.retry")), db=Depends(get_db)):
    lock_state(db)
    user = require_permission(db, user.id, "history.retry")
    retry_delivery(db, delivery_id, user)
    db.commit()
    return {"ok": True}


@app.put("/api/admin/people/{person_id}/role")
def update_role(person_id: str, body: RoleRequest, user=Depends(auth.admin), db=Depends(get_db)):
    raise HTTPException(410, "授权接口已升级，请刷新页面后使用员工授权")


@app.post("/api/admin/directory/sync")
def request_sync(user=Depends(auth.admin), db=Depends(get_db)):
    state = lock_state(db)
    require_manager(db, user.id)
    state.sync_requested = True
    state.sync_retry_at = None
    db.commit()
    return {"ok": True}


@app.get("/api/admin/directory/schedule")
def get_sync_schedule(user=Depends(auth.admin), db=Depends(get_db)):
    return schedule_view(db.get(SystemState, 1))


@app.put("/api/admin/directory/schedule")
def update_sync_schedule(body: SyncScheduleRequest, user=Depends(auth.admin), db=Depends(get_db)):
    state = lock_state(db)
    require_manager(db, user.id)
    changed = (state.sync_enabled, state.sync_interval_days, state.sync_time) != (body.enabled, body.interval_days, body.time)
    state.sync_enabled = body.enabled
    state.sync_interval_days = body.interval_days
    state.sync_time = body.time
    if changed or body.enabled and not state.next_sync_at:
        state.next_sync_at = first_sync_at(now_utc(), body.time, body.interval_days) if body.enabled else None
    db.commit()
    return schedule_view(state)
