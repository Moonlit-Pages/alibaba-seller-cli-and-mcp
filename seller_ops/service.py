"""The single application-service API used by both CLI and MCP."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib, json, os, shutil, uuid, time
from pathlib import Path
from .store import Store
from .money import total
from .extract import extract
from .transports import deliver
from .official import STATUS as OFFICIAL_STATUS
from .flows import condition_matches, validate as validate_flow
from .notifications import TransportError, secret_label, send as send_notification


class OpsError(Exception):
    def __init__(self, code, message, retryable=False):
        self.error = {"code": code, "message": message, "retryable": retryable}
        super().__init__(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def uid(prefix):
    return prefix + "_" + uuid.uuid4().hex[:16]


def public_case(x):
    return {k: v for k, v in x.items() if k != "body"}


class SellerOps:
    def __init__(self, company_id, create=True, mcp_mode=False):
        if not company_id:
            raise OpsError("company_required", "company_id is required")
        try:
            self.s = Store(company_id, create=create)
        except ValueError as e:
            raise OpsError("invalid_company", str(e))
        except FileNotFoundError:
            raise OpsError("not_found", "company not found") from None
        self.company_id = company_id
        self.mcp_mode = mcp_mode

    def close(self):
        """Release the per-company database connection."""
        store = getattr(self, "s", None)
        if store is not None:
            self.s = None
            store.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def _get(self, k, i):
        x = self.s.get(k, i)
        if not x:
            raise OpsError("not_found", f"{k} not found")
        return x

    def _listing(self):
        from .listing import Listing
        return Listing(self.s.directory)

    @staticmethod
    def _require_confirm(confirm):
        """Accept an explicit JSON boolean true, never a truthy substitute."""
        if confirm is not True:
            raise OpsError("confirm_true_required", "confirm:true is required")

    @staticmethod
    def _require_boolean(value, name):
        """Reject strings and numbers where a JSON boolean is required."""
        if not isinstance(value, bool):
            raise OpsError(f"{name}_boolean_required", f"{name} must be a boolean")

    def listing_connect(self, app_key, app_secret, redirect_uri, code=None, state=None, **a):
        return self._listing().connect(app_key, app_secret, redirect_uri, code, state)

    def listing_status(self, **a):
        return self._listing().status()

    def listing_schema(self, category_id, language="en_US", publish_type="default", refresh=False, **a):
        return self._listing().brief_schema(category_id, language, publish_type, bool(refresh))

    def listing_brief_preview(self, brief, refresh=False, **a):
        return self._listing().brief_preview(brief, refresh=bool(refresh))

    def listing_brief_draft(self, brief, confirm=False, **a):
        self._require_boolean(confirm, "confirm")
        return self._listing().brief_draft(brief, confirm=confirm)

    def listing_render_draft(self, product_id, category_id, language="en_US", **a):
        return self._listing().render_draft(product_id, category_id, language)

    def listing_detail_render(self, confirm=False, spec=None, spec_file=None, out_dir=None, cjk="auto", **a):
        self._require_boolean(confirm, "confirm")
        return self._listing().render_detail(spec=spec, spec_file=spec_file, out_dir=out_dir, cjk=cjk, confirm=confirm)

    def listing_main_images(self, confirm=False, assets=None, assets_file=None, out_dir=None, **a):
        self._require_boolean(confirm, "confirm")
        return self._listing().prepare_main_images(assets=assets, assets_file=assets_file, out_dir=out_dir, confirm=confirm)

    def listing_copy_generate(self, kind="product_detail", payload=None, confirm=False, **a):
        self._require_boolean(confirm, "confirm")
        return self._listing().generate_copy(kind=kind, payload=payload, confirm=confirm)

    def listing_category_attributes(self, category_id, **a):
        return self._listing().category_attributes(category_id)

    def listing_category_level_attributes(self, category_id, params=None, **a):
        return self._listing().category_level_attributes(category_id, params)

    def listing_product_groups(self, group_id=-1, **a):
        return self._listing().product_groups(group_id)

    def listing_video_query(self, current_page=1, page_size=20, **a):
        return self._listing().video_query(current_page, page_size)

    def listing_video_relations(self, video_id=None, relation_type="videoId", **a):
        return self._listing().video_relations(video_id, relation_type)

    def listing_product_id_transform(self, ids, action="encrypt", language="ENGLISH", **a):
        return self._listing().product_id_transform(ids, action, language)

    def listing_product_schema_render(self, product_id, category_id, language="en_US", **a):
        return self._listing().product_schema_render(product_id, category_id, language)

    def listing_shipping(self, shipping_template_id=None, **a):
        return self._listing().shipping(shipping_template_id)

    def listing_init(self, product_key=None, **a):
        return self._listing().init(product_key)

    def listing_validate(self, product_key, **a):
        return self._listing().validate(product_key)

    def listing_upload(self, product_key, confirm=False, draft=False, **a):
        self._require_boolean(confirm, "confirm")
        self._require_boolean(draft, "draft")
        return self._listing().upload(product_key, confirm=confirm, draft=draft)

    def listing_list(self, **a):
        return self._listing().list()

    def listing_get(self, product_key, **a):
        return self._listing().get(product_key)

    def listing_keywords_import(self, file, source_date=None, allow_sourcing_claims=False, **a):
        return self._listing().keywords_import(self._input_file(file, ("imports", "listing")), source_date, bool(allow_sourcing_claims))

    def listing_keywords_list(self, limit=100, topic=None, **a):
        return self._listing().keywords_list(limit, topic)

    def listing_import(self, file, confirm=False, **a):
        self._require_boolean(confirm, "confirm")
        return self._listing().import_workbook(self._input_file(file, ("imports", "listing")), confirm)

    def listing_plan(self, per_product=3, output=None, **a):
        return self._listing().plan(per_product, output)

    def listing_approve(self, combo, confirm=False, **a):
        self._require_confirm(confirm)
        return self._listing().approve(combo, True)

    def listing_run(self, confirm=False, workers=3, posts_per_day=20, product_cap=3, call_interval=1.5, **a):
        self._require_boolean(confirm, "confirm")
        return self._listing().run(confirm, workers, posts_per_day, product_cap, call_interval)

    def listing_reconcile(self, combo, confirm=False, **a):
        self._require_boolean(confirm, "confirm")
        return self._listing().reconcile(combo, confirm)

    def _input_file(self, value, roots):
        """Resolve an existing regular file below one of this company's roots."""
        candidate = Path(value).expanduser()
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            raise OpsError("invalid_path", "input must be an existing permitted file") from None
        company_root = self.s.directory.resolve(strict=True)
        allowed = []
        for name in roots:
            raw_root = self.s.directory / name
            try:
                root = raw_root.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            if root.is_dir() and root.is_relative_to(company_root):
                allowed.append(root)
        if not resolved.is_file() or not any(resolved.is_relative_to(root) for root in allowed):
            raise OpsError("invalid_path", "input file is outside the permitted company directory")
        return resolved

    def _idem(self, kind, key, payload, create):
        if not key:
            raise OpsError("idempotency_required", "idempotency_key is required")
        fp = hashlib.sha256(
            json.dumps(
                payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode()
        ).hexdigest()
        row = self.s.cx.execute(
            "SELECT fingerprint,object_id,status FROM idempotency WHERE kind=? AND key=?",
            (kind, key),
        ).fetchone()
        if row:
            if row[0] != fp:
                raise OpsError(
                    "idempotency_conflict", "key was used with different content"
                )
            if row[2] != "complete" or not row[1]:
                raise OpsError("idempotency_ambiguous", "a previous operation may have executed", True)
            return dict(self._get(kind, row[1]), duplicate=True)
        try:
            self.s.cx.execute("BEGIN IMMEDIATE")
            self.s.cx.execute("INSERT INTO idempotency(kind,key,fingerprint,object_id,status) VALUES(?,?,?,?,?)", (kind, key, fp, None, "pending"))
            self.s.cx.commit()
        except __import__("sqlite3").IntegrityError:
            self.s.cx.rollback()
            return self._idem(kind, key, payload, create)
        try:
            obj = create()
        except Exception as exc:
            self.s.cx.rollback()
            # An ambiguous transport outcome must remain blocked.  Failures
            # known to happen before execution are safe to retry with the key.
            if not bool(getattr(exc, "ambiguous", False)):
                self.s.cx.execute("DELETE FROM idempotency WHERE kind=? AND key=? AND status='pending'", (kind, key))
                self.s.cx.commit()
            raise
        self.s.put(kind, obj["id"], obj)
        self.s.cx.execute(
            "UPDATE idempotency SET object_id=?,status='complete' WHERE kind=? AND key=?", (obj["id"], kind, key)
        )
        self.s.cx.commit()
        return dict(obj, duplicate=False)

    def company_init(self, **a):
        existing = self.s.get("company", self.company_id)
        if existing:
            return dict(existing, duplicate=True)
        return self.s.put(
            "company", self.company_id, {"id": self.company_id, "created_at": now()}
        )

    def company_get(self, **a):
        return self._get("company", self.company_id)

    def doc_add(self, file, kind, title, language="en", version="1", approved=False, idempotency_key=None, **a):
        if kind not in ("brochure", "proposal", "other"):
            raise OpsError("invalid_kind", "invalid document kind")
        source = self._input_file(file, ("docs",))
        data = source.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        key = idempotency_key or digest

        def create():
            oid = uid("doc")
            target = self.s.directory / (oid + source.suffix.lower())
            target.write_bytes(data)
            return {
                "id": oid,
                "kind": kind,
                "title": title,
                "language": language,
                "version": str(version),
                "approved": bool(approved),
                "sha256": digest,
                "file": str(target),
                "created_at": now(),
            }

        return self._idem(
            "doc", key, {"sha256": digest, "kind": kind, "title": title, "language": language, "version": str(version), "approved": bool(approved)}, create
        )

    def doc_list(self, **a):
        return {"items": self.s.list("doc")}

    def doc_get(self, doc_id, **a):
        return self._get("doc", doc_id)

    def doc_remove(self, doc_id, **a):
        document = self._get("doc", doc_id)
        for flow in self.s.list("flow"):
            if flow.get("active") and any(step.get("config", {}).get("doc_id") == doc_id for step in flow.get("steps", [])):
                raise OpsError("document_in_use", "an active flow references this document")
        Path(document["file"]).unlink(missing_ok=True)
        self.s.remove("doc", doc_id)
        return {"id": doc_id, "removed": True}

    def doc_send(
        self, case_id, doc_id, idempotency_key=None, confirm_token=None, send=False, **a
    ):
        self._get("case", case_id)
        doc = self._get("doc", doc_id)
        if not doc.get("approved", False):
            raise OpsError("document_not_approved", "only an approved document version may be sent")
        key = idempotency_key or case_id + ":" + doc["sha256"]
        payload = {
            "case_id": case_id,
            "doc_id": doc_id,
            "sha256": doc["sha256"],
            "language": doc["language"],
            "version": doc["version"],
        }
        if not send:
            return dict(
                deliver(self.s, "send-file", payload, confirm_token, False, key),
                kind="document",
            )
        return self._idem(
            "delivery",
            key,
            payload,
            lambda: dict(
                deliver(self.s, "send-file", payload, confirm_token, send, key),
                id=uid("delivery"),
                kind="document",
                case_id=case_id,
                doc_id=doc_id,
            ),
        )

    def pricelist_set(self, items, notes=None, source_doc_id=None, **a):
        if source_doc_id:
            self._get("doc", source_doc_id)
        for item in items:
            for tier in item.get("tiers", []):
                if int(tier["min_qty"]) < 1 or Decimal(str(tier["unit_price"])) < 0:
                    raise OpsError("invalid_pricelist", "invalid quantity tier")
        value = {"id": "current", "items": items, "notes": notes or [], "source_doc_id": source_doc_id, "updated_at": now()}
        return self.s.put("pricelist", "current", value)

    def pricelist_get(self, **a):
        return self._get("pricelist", "current")

    def setup_check(self, stage, mock=None, **a):
        if stage not in ("account", "materials", "rules", "channels", "test", "active"):
            raise OpsError("invalid_stage", "unknown setup stage")
        checks = {"account": bool(mock or self.s.get("setup", "account")), "materials": bool(self.s.list("doc") and self.s.get("pricelist", "current")), "rules": any(x.get("active") for x in self.s.list("flow")), "channels": any(x.get("last_test", {}).get("ok") for x in self.s.list("channel")), "test": bool(self.s.get("setup", "test")), "active": any(x.get("active") for x in self.s.list("flow"))}
        passed = checks[stage]
        evidence = {"checked_at": now(), "result": "passed" if passed else "failed"}
        self.s.put("setup", stage, {"id": stage, "passed": passed, "evidence": evidence})
        return {"stage": stage, "state": "done" if passed else "blocked", "evidence": evidence}

    def setup_status(self, **a):
        labels = {"account":"账户关联", "materials":"简介/提案/产品数据/价目表", "rules":"销售规则", "channels":"通知渠道", "test":"预习考试", "active":"激活"}
        fix_tools = {"account":"setup_check", "materials":"setup_docs_add", "rules":"flow_create", "channels":"notify_channel_add", "test":"flow_preview", "active":"flow_activate"}
        rows = []
        for stage, label in labels.items():
            saved = self.s.get("setup", stage); passed = bool(saved and saved.get("passed"))
            if stage == "materials": passed = bool(self.s.list("doc") and self.s.get("pricelist", "current"))
            elif stage == "rules": passed = bool(self.s.list("flow"))
            elif stage == "channels": passed = any(x.get("last_test", {}).get("ok") for x in self.s.list("channel"))
            elif stage == "active": passed = any(x.get("active") for x in self.s.list("flow"))
            blockers = [] if passed else [{"code": stage + "_required", "message": label + "需要", "fix_tool": fix_tools[stage]}]
            rows.append({"stage": stage, "label": label, "state": "done" if passed else ("blocked" if stage == "account" else "todo"), "blockers": blockers, "evidence": (saved or {}).get("evidence")})
        return {"stages": rows}

    def case_ingest(
        self,
        inquiry_id,
        cid,
        message_id,
        sender,
        timestamp,
        body,
        product_ids=None,
        campaign_id=None,
        **a,
    ):
        if self.s.cx.execute(
            "SELECT 1 FROM messages WHERE message_id=?", (message_id,)
        ).fetchone():
            marker = self.s.get("metric", "duplicate_inquiries") or {"id": "duplicate_inquiries", "events": []}
            marker["events"].append({"message_id": message_id, "timestamp": timestamp})
            self.s.put("metric", marker["id"], marker)
            return {"processed": 0, "duplicate": True}
        ik = inquiry_id + ":" + cid
        row = self.s.cx.execute(
            "SELECT case_id FROM messages WHERE inquiry_key=? LIMIT 1", (ik,)
        ).fetchone()
        case_id = row[0] if row else uid("case")
        case = self.s.get("case", case_id) or {
            "id": case_id,
            "inquiry_id": inquiry_id,
            "cid": cid,
            "status": "open",
            "created_at": timestamp,
            "message_count": 0,
            "product_ids": [],
        }
        case["message_count"] += 1
        case["updated_at"] = timestamp
        case["product_ids"] = sorted(set(case["product_ids"] + (product_ids or [])))
        if campaign_id:
            case["campaign_id"] = campaign_id
        self.s.cx.execute(
            "INSERT INTO messages VALUES(?,?,?,?,?)",
            (
                message_id,
                ik,
                case_id,
                body,
                json.dumps({"sender": sender, "timestamp": timestamp}),
            ),
        )
        self.s.cx.commit()
        self.s.put("case", case_id, case)
        return {"processed": 1, "case": public_case(case)}

    def case_get(self, case_id, **a):
        case = public_case(self._get("case", case_id))
        case["extraction"] = self.case_extract(case_id)
        return case

    def case_list(
        self,
        status=None,
        start=None,
        end=None,
        cursor=None,
        limit=50,
        page=None,
        page_size=None,
        **a,
    ):
        """List cases with date/status filters and an opaque numeric cursor."""
        rows = [public_case(x) for x in self.s.list("case")]
        rows = [x for x in rows if not status or x["status"] == status]
        rows = [
            x
            for x in rows
            if not start or x.get("updated_at", x["created_at"]) >= start
        ]
        rows = [
            x for x in rows if not end or x.get("updated_at", x["created_at"]) <= end
        ]
        if page is not None:
            size = int(page_size or limit)
            offset = (int(page) - 1) * size
        else:
            size = min(max(int(limit), 1), 200)
            offset = int(cursor or 0)
        items = rows[offset : offset + size]
        next_cursor = str(offset + size) if offset + size < len(rows) else None
        return {"items": items, "total": len(rows), "cursor": next_cursor}

    def field_define(self, key, label, question, patterns, idempotency_key=None, **a):
        obj = {
            "id": key,
            "key": key,
            "label": label,
            "question": question,
            "patterns": patterns,
        }
        return self._idem("field", idempotency_key or key, obj, lambda: obj)

    def case_extract(self, case_id, **a):
        self._get("case", case_id)
        bodies = [
            r[0]
            for r in self.s.cx.execute(
                "SELECT body FROM messages WHERE case_id=? ORDER BY rowid", (case_id,)
            )
        ]
        return extract(bodies, self.s.list("field"))

    def reply_draft(self, case_id, template=None, fields=None, **a):
        info = self.case_extract(case_id)
        requested = list(fields or info["fields_missing"])
        missing = [key for key in requested if not info["fields_present"].get(key)]
        definitions = {x["key"]: x for x in self.s.list("field")}
        questions = [
            definitions[key]["question"]
            for key in missing
            if key in definitions
        ]
        undefined = [key for key in missing if key not in definitions]
        if undefined:
            questions.append("Please provide " + ", ".join(undefined) + ".")
        return {
            "case_id": case_id,
            "text": ((template + " ") if template else "") + " ".join(questions),
            "asked_fields": missing,
            "needsReview": False,
        }

    def reply_send(
        self, case_id, text, idempotency_key, confirm_token=None, send=False, **a
    ):
        self._get("case", case_id)
        payload = {"case_id": case_id, "text": text}
        if not send:
            return dict(
                deliver(self.s, "reply", payload, confirm_token, False, idempotency_key), kind="reply"
            )
        return self._idem(
            "delivery",
            idempotency_key,
            payload,
            lambda: dict(
                deliver(self.s, "reply", payload, confirm_token, send, idempotency_key),
                id=uid("delivery"),
                kind="reply",
                case_id=case_id,
            ),
        )

    def order_draft_create(
        self,
        case_id,
        items,
        shipping_fee,
        incoterm,
        valid_until,
        idempotency_key,
        total_amount=None,
        **a,
    ):
        self._get("case", case_id)
        price = self.s.get("pricelist", "current")
        resolved, needs_review = [], False
        for item in items:
            row = dict(item); qty = int(row.get("qty", 0))
            if row.get("unit_price") is None and price:
                product = next((x for x in price["items"] if x["sku"] == row.get("sku")), None)
                tiers = [x for x in (product or {}).get("tiers", []) if qty >= int(x["min_qty"])]
                if tiers:
                    tier = max(tiers, key=lambda x: int(x["min_qty"])); row["unit_price"] = str(tier["unit_price"]); row["currency"] = product["currency"]
            if row.get("unit_price") is None: needs_review = True
            if row.get("unit_price") is not None and not row.get("currency"):
                raise OpsError("invalid_money", "priced items require currency")
            resolved.append(row)
        freight_pending = not shipping_fee or shipping_fee.get("status") == "pending"
        if freight_pending:
            currencies = {x.get("currency") for x in resolved if x.get("currency")}
            if any(x.get("unit_price") is None for x in resolved) or len(currencies) != 1:
                subtotal = None
            else:
                subtotal = {"amount": str(sum(__import__("decimal").Decimal(str(x["unit_price"])) * int(x["qty"]) for x in resolved).quantize(__import__("decimal").Decimal("0.01"))), "currency": currencies.pop()}
            computed = None
            shipping_fee = {"status": "pending"}
        else:
            try: computed = total(resolved, shipping_fee)
            except ValueError as e: raise OpsError("invalid_money", str(e))
            subtotal = {"amount": str(__import__("decimal").Decimal(computed["amount"]) - __import__("decimal").Decimal(shipping_fee["amount"])), "currency": computed["currency"]}
        if total_amount and total_amount != computed:
            raise OpsError("total_mismatch", "provided total does not match")
        payload = {
            "case_id": case_id,
            "items": resolved,
            "shipping_fee": shipping_fee,
            "incoterm": incoterm,
            "valid_until": valid_until,
            "items_subtotal": subtotal,
            "final_total": computed,
            "total": computed,
            "needs_review": needs_review or freight_pending,
        }
        return self._idem(
            "order",
            idempotency_key,
            payload,
            lambda: dict(
                payload, id=uid("order"), created_at=now(), official=OFFICIAL_STATUS
            ),
        )

    def order_draft_get(self, order_id, **a):
        return self._get("order", order_id)

    def order_draft_list(self, case_id=None, **a):
        return {
            "items": [
                x
                for x in self.s.list("order")
                if not case_id or x["case_id"] == case_id
            ]
        }

    def quote_create(self, order_id, valid_until, idempotency_key, **a):
        order = self._get("order", order_id)
        pending = order["shipping_fee"].get("status") == "pending"
        if pending: computed = None
        else:
            try: computed = total(order["items"], order["shipping_fee"])
            except ValueError as e: raise OpsError("invalid_money", str(e))
            if computed != order["total"]: raise OpsError("total_mismatch", "order snapshot total mismatch")
        payload = {
            "order_id": order_id,
            "valid_until": valid_until,
            "order_snapshot": order,
            "total": computed,
            "items_subtotal": order.get("items_subtotal"),
            "freight": order["shipping_fee"],
            "final_total": computed,
        }
        return self._idem(
            "quote",
            idempotency_key,
            payload,
            lambda: dict(
                payload,
                id=uid("quote"),
                link="seller-ops://quote/" + order_id,
                official=OFFICIAL_STATUS,
                created_at=now(),
            ),
        )

    def quote_get(self, quote_id, **a):
        return self._get("quote", quote_id)

    def quote_list(self, order_id=None, **a):
        return {
            "items": [
                x
                for x in self.s.list("quote")
                if not order_id or x["order_id"] == order_id
            ]
        }

    def order_confirm(self, order_id, confirmed_at, source, idempotency_key, **a):
        """Record an internal confirmation; never call an official order API."""
        if source not in ("manual", "official_unverified"):
            raise OpsError("invalid_source", "source must be manual or official_unverified")
        order = self._get("order", order_id)
        quote = next((x for x in self.s.list("quote") if x.get("order_id") == order_id), None)
        payload = {"order_id": order_id, "case_id": order["case_id"], "quote_id": quote.get("id") if quote else None, "confirmed_at": confirmed_at, "source": source, "final_total": order.get("final_total", order.get("total")), "official": OFFICIAL_STATUS}
        confirmed = self._idem("confirmed_order", idempotency_key, payload, lambda: dict(payload, id=uid("confirmed"), created_at=now()))
        runs = self.run_list(order["case_id"])["items"]
        if runs:
            run = runs[-1]
            run["state"] = "completed"
            run["next_action"] = "确定订单——无后续联系"
            run.pop("waiting_for", None)
            run.pop("due_at", None)
            self.s.put("run", run["id"], run)
        return confirmed

    def _deal_stage(self, case_id):
        """Derive a case's transaction stage only from persisted deal records."""
        if any(item.get("case_id") == case_id for item in self.s.list("confirmed_order")):
            return "order_confirmed"
        orders = [item for item in self.s.list("order") if item.get("case_id") == case_id]
        order_ids = {item["id"] for item in orders}
        quotes = [item for item in self.s.list("quote") if item.get("order_id") in order_ids]
        if quotes:
            return "quote_ready" if any(item.get("final_total") is not None for item in quotes) else "quote_draft"
        return "order_draft" if orders else "none"

    @staticmethod
    def _deal_next_action(deal_stage, fallback):
        labels = {"quote_draft": "创建报价/等待确认", "quote_ready": "确认报价/等待发货", "order_draft": "等待订单草稿确认", "order_confirmed": "确定订单——无后续联系"}
        return labels.get(deal_stage, fallback)

    def flow_create(self, name, match=None, idempotency_key=None, **a):
        payload = {"name": name, "match": match or {}, "steps": []}
        return self._idem(
            "flow",
            idempotency_key or name,
            payload,
            lambda: dict(
                payload, id=uid("flow"), version=1, active=False, created_at=now()
            ),
        )

    def flow_get(self, flow_id, **a):
        return self._get("flow", flow_id)

    def flow_list(self, **a):
        return {"items": self.s.list("flow")}

    def _flow_edit(self, flow_id, edit):
        flow = self._get("flow", flow_id)
        edit(flow)
        flow["version"] += 1
        flow["active"] = False
        self.s.put("flow", flow_id, flow)
        return flow

    def flow_step_add(self, flow_id, kind, config=None, index=None, **a):
        self._validate_step_references(kind, config or {})
        step = {"id": uid("step"), "kind": kind, "config": config or {}}
        return self._flow_edit(
            flow_id,
            lambda f: f["steps"].insert(
                len(f["steps"]) if index is None else int(index), step
            ),
        )

    def flow_step_update(self, flow_id, step_id, kind=None, config=None, **a):
        def edit(f):
            step = next((x for x in f["steps"] if x["id"] == step_id), None)
            if not step:
                raise OpsError("not_found", "step not found")
            if kind is not None:
                step["kind"] = kind
            if config is not None:
                self._validate_step_references(kind or step["kind"], config)
                step["config"] = config

        return self._flow_edit(flow_id, edit)

    def _validate_step_references(self, kind, config):
        if kind == "notify" and config.get("channel_id"):
            self._get("channel", config.get("channel_id"))
        if kind == "send_document":
            self._get("doc", config.get("doc_id"))

    def flow_step_move(self, flow_id, step_id, index, **a):
        def edit(f):
            candidates = [x for x in f["steps"] if x["id"] == step_id]
            if not candidates:
                raise OpsError("not_found", "step not found")
            f["steps"].remove(candidates[0])
            f["steps"].insert(int(index), candidates[0])

        return self._flow_edit(flow_id, edit)

    def flow_step_remove(self, flow_id, step_id, **a):
        def edit(flow):
            if not any(step["id"] == step_id for step in flow["steps"]):
                raise OpsError("not_found", "step not found")
            flow["steps"] = [step for step in flow["steps"] if step["id"] != step_id]

        return self._flow_edit(flow_id, edit)

    def flow_validate(self, flow_id, **a):
        return validate_flow(self._get("flow", flow_id))

    def flow_activate(self, flow_id, **a):
        flow = self._get("flow", flow_id)
        check = validate_flow(flow)
        if not check["valid"]:
            raise OpsError("invalid_flow", "flow validation failed")
        for other in self.s.list("flow"):
            if other["active"]:
                other["active"] = False
                self.s.put("flow", other["id"], other)
        flow["active"] = True
        self.s.put("flow", flow_id, flow)
        evidence = {"checked_at": now(), "result": "passed"}
        self.s.put("setup", "active", {"id": "active", "passed": True, "evidence": evidence})
        self.s.put("setup", "rules", {"id": "rules", "passed": True, "evidence": evidence})
        return flow

    def flow_deactivate(self, flow_id, **a):
        flow = self._get("flow", flow_id)
        flow["active"] = False
        self.s.put("flow", flow_id, flow)
        return flow

    def flow_describe(self, flow_id, **a):
        flow = self._get("flow", flow_id)
        nodes, edges = [], []
        for index, step in enumerate(flow["steps"]):
            config = step.get("config", {})
            nodes.append({"id": step["id"], "kind": step["kind"], "label": config.get("label", step["kind"]), "question": config.get("question"), "fields": config.get("fields", [])})
            if index + 1 < len(flow["steps"]):
                edges.append({"from": step["id"], "to": flow["steps"][index + 1]["id"], "condition": "next"})
            if step["kind"] == "condition":
                for branch in ("then", "else"):
                    if config.get(branch): edges.append({"from": step["id"], "to": config[branch], "condition": {branch: config.get("when")}})
        return {"id": flow["id"], "name": flow["name"], "version": flow["version"], "active": flow["active"], "nodes": nodes, "edges": edges}

    def flow_preview(self, sample_message, flow_id=None, active=False, **a):
        flow = self._get("flow", flow_id) if flow_id else next((x for x in self.s.list("flow") if x.get("active")), None)
        if not flow: raise OpsError("not_found", "flow not found")
        info = extract([sample_message], self.s.list("field")); path, questions, drafts = [], [], []
        for step in flow["steps"]:
            path.append(step["id"]); config = step.get("config", {})
            if step["kind"] == "ask_missing":
                missing = [x for x in config.get("fields", []) if x not in info["fields_present"]]
                if missing: questions.append({"fields": missing, "question": config.get("question")})
            if step["kind"] in ("send_document", "reply"): drafts.append(config.get("text", ""))
        previous = self.s.get("setup", "test") or {}
        count = previous.get("evidence", {}).get("preview_count", 0) + 1
        self.s.put("setup", "test", {"id":"test", "passed":True, "evidence":{"checked_at":now(), "result":"passed", "preview_count":count}})
        return {"flow_id": flow["id"], "version": flow["version"], "path": path, "extracted": info, "questions": questions, "drafts": drafts, "next_action": questions[0] if questions else "complete", "deliveries": 0}

    def flow_run_event(self, event, max_retries=3, now_value=None, sleep=None, **a):
        """Ingest an event and create or resume one deterministic flow run."""
        ingested = self.case_ingest(**event)
        case_id = (ingested.get("case") or {}).get("id")
        if not case_id:
            row = self.s.cx.execute(
                "SELECT case_id FROM messages WHERE message_id=?",
                (event["message_id"],),
            ).fetchone()
            case_id = row[0] if row else None
        waiting = [
            run
            for run in self.s.list("run")
            if run["case_id"] == case_id and run["state"] == "waiting"
        ]
        if ingested["processed"] == 0:
            return {"processed": 0, "runs_created": 0, "deliveries": 0}
        if self._deal_stage(case_id) == "order_confirmed":
            return {"processed": 1, "runs_created": 0, "case_id": case_id, "deliveries": 0}
        if waiting:
            run = waiting[-1]
            flow = self._get("flow", run["flow_id"])
            start_index = next(
                i
                for i, step in enumerate(flow["steps"])
                if step["id"] == run["current_step_id"]
            )
            extracted = self.case_extract(case_id)["fields_present"]
            needed = run.get("waiting_for", {}).get("fields", [])
            if needed and any(not extracted.get(key) for key in needed):
                follow_up_after = run.get("waiting_for", {}).get("follow_up_after")
                current = datetime.fromisoformat(
                    (now_value or now()).replace("Z", "+00:00")
                )
                if follow_up_after:
                    if isinstance(follow_up_after, (int, float)):
                        created = datetime.fromisoformat(
                            run["created_at"].replace("Z", "+00:00")
                        )
                        expired = (current - created).total_seconds() >= follow_up_after
                    else:
                        deadline = datetime.fromisoformat(
                            str(follow_up_after).replace("Z", "+00:00")
                        )
                        expired = current >= deadline
                    already = any(
                        step.get("kind") == "follow_up" for step in run["steps"]
                    )
                    if expired and not already:
                        run["steps"].append(
                            {
                                "step_id": run["current_step_id"],
                                "kind": "follow_up",
                                "status": "completed",
                                "result": {"mock": True},
                            }
                        )
                        self.s.put("run", run["id"], run)
                return {"processed": 1, "runs_created": 0, "run": run}
            start_index += 1
        else:
            flows = [flow for flow in self.s.list("flow") if flow["active"]]
            if not flows:
                return {"processed": 1, "runs_created": 0, "case_id": case_id}
            flow = flows[0]
            preview_case = self._get("case", case_id)
            preview_case["message_bodies"] = [event.get("body", "")]
            if flow.get("match") and not condition_matches({"when": flow["match"]}, preview_case, self.case_extract(case_id)["fields_present"]):
                return {"processed": 1, "runs_created": 0, "case_id": case_id, "deliveries": 0}
            run = {
                "id": uid("run"),
                "flow_id": flow["id"],
                "case_id": case_id,
                "event_id": event["message_id"],
                "state": "running",
                "steps": [],
                "created_at": now_value or now(),
                "flow_version": flow["version"],
            }
            start_index = 0
            channels = self.s.list("channel")
            if channels and not any(step["kind"] == "notify" for step in flow["steps"]):
                try:
                    notice = self.notify_send(channels[0]["id"], event_type="new_inquiry", case_id=case_id, idempotency_key="new-inquiry:" + case_id)
                    run["steps"].append({"step_id": "new_inquiry_notification", "kind": "notify", "status": "completed", "result": notice})
                except Exception as error:
                    # Inquiry persistence must never strand the flow.  Keep the
                    # notification failure as run evidence and continue.
                    run["steps"].append({"step_id": "new_inquiry_notification", "kind": "notify", "status": "failed", "reason": str(error), "retryable": bool(getattr(error, "retryable", False))})
        case = self._get("case", case_id)
        case["message_bodies"] = [
            row[0]
            for row in self.s.cx.execute(
                "SELECT body FROM messages WHERE case_id=? ORDER BY rowid", (case_id,)
            )
        ]
        fields = self.case_extract(case_id)["fields_present"]
        extraction = self.case_extract(case_id)
        handoff = [x for x in extraction.get("intents", []) if x in ("price_negotiation", "delivery_guarantee")]
        if handoff:
            run.update(state="needs_review", assignee="sales_owner", next_action="检查价格和交货日期", due_at=now_value or now(), intents=handoff)
            run["steps"].append({"step_id": "handoff", "kind": "handoff", "status": "needs_review", "result": {"intents": handoff, "draft": {"text": "负责人将核实并回复。", "needsReview": True}}})
            self.s.put("run", run["id"], run)
            return {"processed": 1, "runs_created": 0 if waiting else 1, "run": run, "deliveries": 0}
        shipping_fields = ("street", "city", "postal_code", "country", "recipient", "phone")
        if waiting and "shipping_quote" in extraction["intents"] and all(fields.get(key) for key in shipping_fields):
            run.update(
                state="needs_review",
                current_step_id=flow["steps"][start_index]["id"] if start_index < len(flow["steps"]) else None,
                assignee="sales_owner",
                next_action="freight_check",
                due_at=now_value or now(),
            )
            run["steps"].append(
                {
                    "step_id": run.get("current_step_id"),
                    "kind": "freight_check",
                    "status": "needs_review",
                }
            )
            self.s.put("run", run["id"], run)
            return {"processed": 1, "runs_created": 0, "run": run, "deliveries": 0}
        index_by_id = {step["id"]: i for i, step in enumerate(flow["steps"])}
        index = start_index
        execution_count = 0
        execution_limit = max(1, len(flow["steps"]) * 4)
        while index < len(flow["steps"]):
            execution_count += 1
            if execution_count > execution_limit:
                run.update(state="failed", error_code="flow_step_limit")
                self.s.put("run", run["id"], run)
                raise OpsError("flow_step_limit", "flow exceeded its execution step limit")
            step = flow["steps"][index]
            kind = step["kind"]
            config = step["config"]
            action = {"step_id": step["id"], "status": "completed"}
            try:
                if kind == "condition":
                    matched = condition_matches(config, case, fields)
                    target = config.get("then" if matched else "else")
                    action["result"] = {"matched": matched, "target": target}
                    run["steps"].append(action)
                    index = index_by_id[target] if target else index + 1
                    continue
                if kind == "ask_missing":
                    if config.get("intent") and config["intent"] not in extraction["intents"]:
                        action["result"] = {"skipped": True}
                        run["steps"].append(action)
                        index += 1
                        continue
                    action["result"] = self.reply_draft(
                        case_id, fields=config.get("fields")
                    )
                    if action["result"]["asked_fields"]:
                        run.update(
                            state="waiting",
                            current_step_id=step["id"],
                            waiting_for={
                                "fields": action["result"]["asked_fields"],
                                "follow_up_after": config.get("follow_up_after"),
                            },
                        )
                        run["steps"].append(action)
                        break
                elif kind == "send_document":
                    if config.get("intent") and config["intent"] not in extraction["intents"]:
                        action["result"] = {"skipped": True}
                    else:
                        document = self._get("doc", config["doc_id"])
                        requested = fields.get("language", "en")
                        if document["language"] != requested:
                            action["result"] = {"skipped": True, "reason": "language"}
                        else:
                            key = case_id + ":" + document["sha256"]
                            if os.environ.get("SELLER_OPS_TRANSPORT", "mock") != "mock":
                                raise OpsError("human_confirmation_required", "live flow delivery requires a separate human confirmation")
                            preview = self.doc_send(case_id, document["id"], key)
                            action["result"] = self.doc_send(
                                case_id,
                                document["id"],
                                key,
                                preview["confirm_token"],
                                True,
                            )
                elif kind == "wait_for_reply":
                    run.update(
                        state="waiting", current_step_id=step["id"], waiting_for=config
                    )
                    action["next_action"] = config
                    run["steps"].append(action)
                    break
                elif kind == "create_order_draft":
                    if "price_quote" not in extraction["intents"]:
                        action["result"] = {"skipped": True}
                        run["steps"].append(action)
                        index += 1
                        continue
                    required = ("items", "shipping_fee", "incoterm", "valid_until")
                    if any(key not in config for key in required):
                        action.update(
                            status="needs_review", reason="missing order values"
                        )
                        run["state"] = "needs_review"
                        run["steps"].append(action)
                        break
                    order_config = dict(config)
                    order_config["items"] = [dict(item) for item in config["items"]]
                    if fields.get("quantity"):
                        order_config["items"][0]["qty"] = fields["quantity"]
                    action["result"] = self.order_draft_create(
                        case_id=case_id,
                        idempotency_key=run["id"] + ":" + step["id"],
                        **order_config,
                    )
                    run["order_id"] = action["result"]["id"]
                    if config.get("create_quote"):
                        quote = self.quote_create(
                            run["order_id"],
                            config["valid_until"],
                            run["id"] + ":quote:" + step["id"],
                        )
                        action["result"]["quote_id"] = quote["id"]
                elif kind == "create_quote":
                    order_id = config.get("order_id") or run.get("order_id")
                    if not order_id or not config.get("valid_until"):
                        action.update(
                            status="needs_review", reason="missing quote values"
                        )
                        run["state"] = "needs_review"
                        run["steps"].append(action)
                        break
                    action["result"] = self.quote_create(
                        order_id, config["valid_until"], run["id"] + ":" + step["id"]
                    )
                elif kind == "notify":
                    action["result"] = self.notify_send(
                        config.get("channel_id"),
                        event_type=config.get("event_type", "new_inquiry"),
                        case_id=case_id,
                        idempotency_key=case_id + ":" + config.get("event_type", "new_inquiry") + ":" + config.get("channel_id", ""),
                    )
                else:
                    action["result"] = {"mock": True, **config}
            except Exception as error:
                retryable = bool(getattr(error, "retryable", False))
                attempts = 1
                while retryable and attempts < int(max_retries):
                    if sleep:
                        sleep(2 ** (attempts - 1))
                    attempts += 1
                    try:
                        if kind == "notify":
                            action["result"] = self.notify_send(
                                config.get("channel_id"),
                                event_type=config.get("event_type", "new_inquiry"),
                                case_id=case_id,
                                idempotency_key=case_id + ":" + config.get("event_type", "new_inquiry") + ":" + config.get("channel_id", ""),
                            )
                            action["attempts"] = attempts
                        break
                    except Exception as retried:
                        error = retried
                        retryable = bool(getattr(error, "retryable", False))
                if "result" not in action:
                    action.update(
                        status="failed",
                        reason=str(error),
                        attempts=attempts,
                        retryable=retryable,
                    )
                    run["state"] = "failed"
                    run["steps"].append(action)
                    break
            run["steps"].append(action)
            index += 1
        else:
            run["state"] = "completed"
            run.pop("current_step_id", None)
            run.pop("waiting_for", None)
        self.s.put("run", run["id"], run)
        return {"processed": 1, "runs_created": 0 if waiting else 1, "run": run}

    def run_get(self, run_id, **a):
        return self._get("run", run_id)

    def run_list(self, case_id=None, **a):
        return {
            "items": [
                x for x in self.s.list("run") if not case_id or x["case_id"] == case_id
            ]
        }

    def case_timeline(self, case_id, **a):
        self._get("case", case_id)
        return {"case_id": case_id, "runs": self.run_list(case_id)["items"]}

    def ops_board(self, filters=None, **a):
        items = []
        for case in self.s.list("case"):
            runs = self.run_list(case["id"])["items"]
            run = runs[-1] if runs else {}
            waiting = run.get("waiting_for", {})
            deal_stage = self._deal_stage(case["id"])
            shipping = {"street", "city", "postal_code", "country", "recipient", "phone"}
            waiting_fields = set(waiting.get("fields", []))
            reason = "等待送货地址回复" if waiting_fields & shipping else ("所需信息等待回复" if waiting_fields else None)
            items.append({"case_id": case["id"], "current_stage": run.get("current_step_id", run.get("state", "new")), "deal_stage": deal_stage, "waiting_reason": reason, "next_action": self._deal_next_action(deal_stage, run.get("next_action") or waiting or None), "assignee": run.get("assignee"), "due_at": run.get("due_at"), "last_message_at": case.get("updated_at"), "fields": {key: {"state": "present", "masked": str(value)[:1] + "***"} for key, value in self.case_extract(case["id"])["fields_present"].items()}})
        return {"items": items}

    def case_position(self, case_id, **a):
        self._get("case", case_id)
        runs = self.run_list(case_id)["items"]
        if not runs:
            return {"case_id": case_id, "current_node": None, "path": [], "waiting": None, "deal_stage": self._deal_stage(case_id), "next_action": None}
        run = runs[-1]
        deal_stage = self._deal_stage(case_id)
        return {
            "case_id": case_id,
            "flow": self.flow_describe(run["flow_id"]),
            "current_node": run.get("current_step_id"),
            "path": [x["step_id"] for x in run.get("steps", [])],
            "waiting": run.get("waiting_for"),
            "deal_stage": deal_stage,
            "next_action": self._deal_next_action(deal_stage, run.get("next_action") or run.get("waiting_for")),
        }

    def channel_add(self, name, kind="mock", target=None, secret_ref=None, idempotency_key=None, **a):
        """Add a safely referenced notification channel."""
        if kind not in ("mock", "slack", "telegram"):
            raise OpsError("invalid_kind", "invalid channel kind")
        if kind != "mock" and (not target or not secret_ref):
            raise OpsError("invalid_channel", "target and secret_ref are required")
        try:
            label = secret_label(secret_ref)
        except ValueError as exc:
            raise OpsError("invalid_secret_ref", str(exc)) from None
        # Incoming webhook URLs are credentials, so only the reference is persisted.
        stored_target = "incoming_webhook" if kind == "slack" and str(target).startswith(("http://", "https://")) else target
        payload = {"name": name, "kind": kind, "target": stored_target, "secret_ref": secret_ref, "secret": label}
        return self._idem(
            "channel",
            idempotency_key or name,
            payload,
            lambda: dict(payload, id=uid("channel"), created_at=now()),
        )

    def channel_list(self, **a):
        """List notification channels."""
        return {"items": [self._public_channel(item) for item in self.s.list("channel")]}

    def channel_get(self, channel_id, **a):
        return self._public_channel(self._get("channel", channel_id))

    @staticmethod
    def _public_channel(channel):
        public = {key: value for key, value in channel.items() if key != "secret_ref"}
        target = str(public.get("target") or "")
        public["target"] = (target[:3] + "***" + target[-2:]) if len(target) > 8 else ("***" if target else None)
        return public

    def channel_test(self, channel_id, **a):
        """Test a channel without contacting a network."""
        channel = self._get("channel", channel_id)
        checked = now()
        if self.mcp_mode:
            # MCP is a preview-only surface: do not call the transport and do
            # not turn an unperformed test into durable setup evidence.
            return {
                "channel_id": channel_id,
                "ok": True,
                "status": "preview",
                "tested": False,
                "reason": "mcp_preview_only",
                "checked_at": checked,
            }
        try:
            send_notification(channel, "seller_ops connection test")
            result = {"ok": True, "error_code": None, "retryable": False, "checked_at": checked}
        except TransportError as exc:
            result = {"ok": False, "error_code": exc.code, "retryable": exc.retryable, "checked_at": checked}
        channel["last_test"] = result
        self.s.put("channel", channel_id, channel)
        self.s.put("setup", "channels", {"id": "channels", "passed": result["ok"], "evidence": result})
        return {"channel_id": channel_id, **result}

    def notify_send(self, channel_id, event_type=None, case_id=None, idempotency_key=None, max_retries=3, sleep=None, **a):
        """Send a redacted template and persist one terminal delivery record."""
        if not channel_id:
            channels = self.s.list("channel")
            if not channels:
                raise OpsError("not_found", "channel not found")
            channel_id = channels[0]["id"]
        channel = self._get("channel", channel_id)
        case = self._get("case", case_id) if case_id else None
        event_type = event_type or "notification"
        key = idempotency_key or f"{case_id}:{event_type}:{channel_id}"
        existing = self.s.cx.execute("SELECT object_id,status FROM idempotency WHERE kind='notification' AND key=?", (key,)).fetchone()
        if existing:
            if existing[1] != "complete" or not existing[0]:
                raise OpsError("idempotency_ambiguous", "a previous notification may have executed", True)
            return dict(self._get("notification", existing[0]), duplicate=True)
        company = self.s.get("company", self.company_id) or {}
        stage = "new"
        if case:
            runs = self.run_list(case_id)["items"]
            stage = runs[-1].get("state", "new") if runs else "new"
        safe_message = f"1 个新询价 | {company.get('display_name', self.company_id)} |步骤 {stage} | /c/{self.company_id}/case/{case_id}"
        # MCP callers receive the same safe template preview, but can never
        # obtain a live-send capability.  A human must use the CLI to send.
        if self.mcp_mode:
            obj = {"id": uid("notification"), "status": "preview", "channel_id": channel_id, "event_type": event_type, "case_id": case_id, "message": safe_message, "deliveries": 0, "attempts": 0, "created_at": now()}
            self.s.put("notification", obj["id"], obj)
            fingerprint = hashlib.sha256(json.dumps({"channel_id": channel_id, "event_type": event_type, "case_id": case_id}, sort_keys=True).encode()).hexdigest()
            self.s.cx.execute("INSERT INTO idempotency(kind,key,fingerprint,object_id,status) VALUES(?,?,?,?,?)", ("notification", key, fingerprint, obj["id"], "complete"))
            self.s.cx.commit()
            return dict(obj, duplicate=False)
        attempts, status, code = 0, "failed", None
        while attempts < int(max_retries):
            attempts += 1
            try:
                send_notification(channel, safe_message)
                status = "sent"
                break
            except TransportError as exc:
                code = exc.code
                if exc.ambiguous:
                    status = "ambiguous"
                    break
                if not exc.retryable or attempts >= int(max_retries):
                    status = "failed"
                    break
                delay = 0 if os.environ.get("SELLER_OPS_NOTIFY_TEST_SLEEP_ZERO") == "1" else float(exc.retry_after or 2 ** (attempts - 1))
                (sleep or time.sleep)(delay)
        obj = {"id": uid("notification"), "channel_id": channel_id, "event_type": event_type, "case_id": case_id, "message": safe_message, "status": status, "attempts": attempts, "error_code": code, "created_at": now()}
        self.s.put("notification", obj["id"], obj)
        fingerprint = hashlib.sha256(json.dumps({"channel_id": channel_id, "event_type": event_type, "case_id": case_id}, sort_keys=True).encode()).hexdigest()
        if status == "sent":
            evidence = {"ok": True, "error_code": None, "retryable": False, "checked_at": now(), "result": "passed"}
            channel["last_test"] = evidence
            self.s.put("channel", channel_id, channel)
            self.s.put("setup", "channels", {"id": "channels", "passed": True, "evidence": evidence})
        if status == "sent":
            self.s.cx.execute("INSERT INTO idempotency(kind,key,fingerprint,object_id,status) VALUES(?,?,?,?,?)", ("notification", key, fingerprint, obj["id"], "complete"))
            self.s.cx.commit()
        elif status == "ambiguous":
            self.s.cx.execute("INSERT INTO idempotency(kind,key,fingerprint,object_id,status) VALUES(?,?,?,?,?)", ("notification", key, fingerprint, obj["id"], "ambiguous"))
            self.s.cx.commit()
        if status != "sent":
            raise OpsError("notification_" + status, "notification delivery did not complete", status == "failed")
        return dict(obj, duplicate=False)

    def notify_log(self, channel_id=None, event_type=None, status=None, case_id=None, **a):
        """List mock notification deliveries."""
        items = self.s.list("notification")
        for key, value in (("channel_id", channel_id), ("event_type", event_type), ("status", status), ("case_id", case_id)):
            if value is not None:
                items = [item for item in items if item.get(key) == value]
        return {"items": items}

    def sales_watch(self, source, once=True, **a):
        """Incrementally ingest a finite JSON snapshot without advancing partial cursors."""
        if not once:
            raise OpsError("once_required", "only --once is supported")
        source_file = self._input_file(source, ("inbox",))
        if source_file.suffix.lower() != ".json":
            raise OpsError("invalid_source", "sales watch accepts JSON files only")
        data = json.loads(source_file.read_text())
        items = data if isinstance(data, list) else data.get("items", data.get("messages", []))
        complete = True if isinstance(data, list) else bool(data.get("complete", not data.get("partial", False)))
        cursor = self.s.get("cursor", source)
        processed = 0
        for event in items:
            result = self.flow_run_event(event=event)
            processed += result["processed"]
            case_id = result.get("case_id") or (result.get("run") or {}).get("case_id") or (result.get("case") or {}).get("id")
            if case_id and result["processed"]:
                case = self._get("case", case_id)
                case["watch"] = {"source": source, "detected_at": now()}
                self.s.put("case", case_id, case)
        if complete:
            marker = {"id": source, "last_timestamp": max((x.get("timestamp", "") for x in items), default=(cursor or {}).get("last_timestamp")), "last_id": max((x.get("message_id", "") for x in items), default=(cursor or {}).get("last_id")), "updated_at": now()}
            self.s.put("cursor", source, marker)
        return {"processed": processed, "partial": not complete, "cursor_advanced": complete, "cursor": self.s.get("cursor", source)}

    def ads_import(self, path, **a):
        """Persist only an ads export's summary and coverage, keyed by file hash."""
        source_file = self._input_file(path, ("imports",))
        raw = source_file.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if self.s.get("ads_import", digest):
            return {"imported": 0, "sha256": digest, "duplicate": True}
        data = json.loads(raw)
        if isinstance(data, dict) and isinstance(data.get("result"), dict):
            data = data["result"]
        elif isinstance(data, dict) and isinstance(data.get("data"), dict):
            data = data["data"]
        coverage = data.get("coverage", {}) if isinstance(data, dict) else {}
        period = data.get("period", {}) if isinstance(data, dict) else {}
        account_rows = data.get("account_day") if isinstance(data, dict) else None
        actual_format = isinstance(account_rows, list)
        spend = data.get("spend_by_currency", data.get("spend", {})) if isinstance(data, dict) else {}
        table_coverage = data.get("table_coverage", {}) if isinstance(data, dict) else {}
        requested_dates = data.get("requested_dates", []) if isinstance(data, dict) else []
        covered_dates = data.get("covered_dates", []) if isinstance(data, dict) else []
        missing_dates = data.get("missing_dates", coverage.get("missing_dates", []))
        missing_reasons = data.get("missing_date_reasons", coverage.get("missing_date_reasons", []))
        campaign_ids = data.get("campaign_ids", [])
        product_ids = data.get("product_ids", [])
        table_spend = {}
        daily_spend = []
        if actual_format:
            spend = {}
            for row in account_rows:
                currency = str(row.get("spend_currency") or "unknown")
                amount = Decimal(str(row.get("spend", "0")))
                spend[currency] = str(Decimal(spend.get(currency, "0")) + amount)
                if row.get("date"):
                    daily_spend.append({"date": row["date"], "currency": currency, "amount": str(amount), "source": row.get("source", row.get("scope"))})
            campaign_rows = data.get("campaign_day", [])
            product_rows = data.get("product_day", [])
            campaign_ids = sorted({str(row["campaign_id"]) for row in campaign_rows if row.get("campaign_id") is not None}) or None
            campaign_days = sorted({(str(row["campaign_id"]), str(row["date"])) for row in campaign_rows if row.get("campaign_id") is not None and row.get("date")})
            product_ids = sorted({str(row["product_id"]) for row in product_rows if row.get("product_id") is not None}) or None
            for name, rows in (("account_day", account_rows), ("campaign_day", campaign_rows), ("product_day", product_rows), ("keyword_day", data.get("keyword_day", []))):
                totals = {}
                for row in rows:
                    currency = str(row.get("spend_currency") or "unknown")
                    totals[currency] = str(Decimal(totals.get(currency, "0")) + Decimal(str(row.get("spend", "0"))))
                table_spend[name] = totals or None
                if name not in table_coverage:
                    table_coverage[name] = {
                        "rows": len(rows),
                        "covered_dates": sorted({row.get("date") for row in rows if row.get("date")}),
                        "missing_dates": requested_dates if not rows else [],
                        "reason": "no_raw_rows" if not rows else None,
                    }
            if requested_dates:
                period = {"start": min(requested_dates), "end": max(requested_dates)}
        if not spend and isinstance(data, dict) and data.get("currency") and data.get("total_spend") is not None:
            spend = {data["currency"]: data["total_spend"]}
        obj = {
            "id": digest,
            "sha256": digest,
            "source": data.get("source", "alibaba-data ads report --json"),
            "period": {"start": period.get("start", data.get("start")), "end": period.get("end", data.get("end"))},
            "spend_by_currency": spend,
            "daily_spend": daily_spend,
            "campaign_daily_spend": [
                {"date": row.get("date"), "currency": str(row.get("spend_currency") or "unknown"), "amount": str(Decimal(str(row.get("spend", "0"))))}
                for row in (data.get("campaign_day", []) if actual_format else []) if row.get("date")
            ],
            "table_spend_by_currency": table_spend,
            "coverage": {
                "requested_dates": requested_dates,
                "covered_dates": covered_dates or coverage.get("collected_dates", data.get("collected_dates", [])),
                "missing_dates": missing_dates,
                "missing_date_reasons": missing_reasons,
                "server_available_until": data.get("server_available_until", coverage.get("server_available_until")),
                "incomplete": bool(data.get("incomplete", coverage.get("incomplete", False))),
                "no_raw_rows": bool(coverage.get("no_raw_rows", data.get("no_raw_rows", False))),
                "table_coverage": table_coverage,
            },
            "report_timezone": data.get("report_timezone", coverage.get("report_timezone", "America/Los_Angeles")),
            "campaign_ids": campaign_ids,
            "campaign_days": campaign_days if actual_format else [],
            "product_ids": product_ids,
            "imported_at": now(),
        }
        self.s.put("ads_import", digest, obj)
        return {"imported": 1, "sha256": digest, "duplicate": False, "report": obj}

    def ads_report(self, path=None, **a):
        """Attach a previously exported alibaba-data ads JSON report."""
        if path is None:
            return {"company_id": self.company_id, "items": self.s.list("ads_import")}
        source = self._input_file(path, ("inbox", "imports"))
        data = json.loads(source.read_text())
        if isinstance(data, dict) and isinstance(data.get("result"), dict):
            data = data["result"]
        rows = data.get("campaign_day", data.get("campaigns", [])) if isinstance(data, dict) else []
        ids = sorted({str(row.get("campaign_id", row.get("id"))) for row in rows if row.get("campaign_id", row.get("id")) is not None})
        coverage = data.get("coverage", {}) if isinstance(data, dict) else {}
        missing = coverage.get("missing_dates", data.get("missing_dates", []))
        covered = coverage.get("covered_dates", coverage.get("collected_dates", data.get("covered_dates", [])))
        return {"company_id": self.company_id, "summary": {"campaign_count": len(ids)}, "coverage": {"status": "incomplete" if data.get("incomplete", coverage.get("incomplete", False)) else "complete", "covered_date_count": len(covered), "covered_dates": covered, "missing_date_count": len(missing), "missing_dates": missing}, "campaign_ids": ids}

    def ads_campaigns(self, path, **a):
        """Return campaigns from an exported ads report."""
        report = self.ads_report(path)
        return {"items": [{"campaign_id": value} for value in report["campaign_ids"]]}

    def cert_list(self, **a):
        """Return the intentionally unverified official-adapter placeholder."""
        return {"items": [], "status": "unverified"}

    def official_status(self, **a):
        """Return official API research status without making API calls."""
        return OFFICIAL_STATUS

    @staticmethod
    def _rate(numerator, denominator):
        return {"numerator": numerator, "denominator": denominator, "value": numerator / denominator if denominator else None}

    def analytics_summary(self, start, end, **a):
        within = lambda value: value is not None and (start == "全部" or value[:10] >= start[:10]) and (end == "全部" or value[:10] <= end[:10])
        cases = [x for x in self.s.list("case") if within(x.get("created_at"))]
        case_ids = {x["id"] for x in cases}
        all_quotes = [q for q in self.s.list("quote") if (q.get("order_snapshot") or {}).get("case_id") in case_ids]
        latest = {}
        for quote in all_quotes:
            current = latest.get(quote.get("order_id"))
            if current is None or quote.get("created_at", "") > current.get("created_at", ""):
                latest[quote.get("order_id")] = quote
        quotes = list(latest.values())
        quote_cases = {(q.get("order_snapshot") or {}).get("case_id") for q in quotes}
        confirmed = [x for x in self.s.list("confirmed_order") if x.get("case_id") in case_ids and within(x.get("confirmed_at"))]
        deliveries = [x for x in self.s.list("delivery") if x.get("case_id") in case_ids and x.get("status") == "sent"]
        responded = {x["case_id"] for x in deliveries if x.get("kind") in ("reply", "document")}
        amounts = {}
        def add(currency, key, amount):
            row = amounts.setdefault(currency, {"quote_subtotal": "0.00", "pending_quote_subtotal": "0.00", "confirmed_order_amount": "0.00", "unconfirmed_count": 0})
            row[key] = str((Decimal(row[key]) + Decimal(str(amount))).quantize(Decimal("0.01")))
        for quote in quotes:
            subtotal = quote.get("items_subtotal")
            if quote.get("final_total") is None:
                currency = (subtotal or {}).get("currency", "UNKNOWN")
                row = amounts.setdefault(currency, {"quote_subtotal": "0.00", "pending_quote_subtotal": "0.00", "confirmed_order_amount": "0.00", "unconfirmed_count": 0})
                row["unconfirmed_count"] += 1
                if subtotal: add(currency, "pending_quote_subtotal", subtotal["amount"])
            elif subtotal:
                add(subtotal["currency"], "quote_subtotal", subtotal["amount"])
        for order in confirmed:
            value = order.get("final_total")
            if value: add(value["currency"], "confirmed_order_amount", value["amount"])
            else:
                amounts.setdefault("UNKNOWN", {"quote_subtotal": "0.00", "pending_quote_subtotal": "0.00", "confirmed_order_amount": "0.00", "unconfirmed_count": 0})["unconfirmed_count"] += 1
        stages = {}
        deal_stages = {stage: 0 for stage in ("none", "quote_draft", "quote_ready", "order_draft", "order_confirmed")}
        review = 0
        for case_id in case_ids:
            deal_stages[self._deal_stage(case_id)] += 1
            runs = self.run_list(case_id)["items"]
            if runs:
                node = runs[-1].get("current_step_id") or runs[-1].get("state", "new")
                stages[node] = stages.get(node, 0) + 1
                review += runs[-1].get("state") == "needs_review"
        notifications = {}
        for item in self.s.list("notification"):
            if item.get("case_id") in case_ids: notifications[item["status"]] = notifications.get(item["status"], 0) + 1
        duplicate_events = (self.s.get("metric", "duplicate_inquiries") or {}).get("events", [])
        linked = sum(bool(x.get("quote_id")) for x in confirmed)
        count = len(cases)
        return {"company_id": self.company_id, "period": {"start": start, "end": end}, "reported_at": now(), "report_timezone": "UTC", "source": "seller_ops SQLite", "inquiries": count, "new_inquiries": {"count": count, "duplicates_excluded": sum(within(x.get("timestamp")) for x in duplicate_events)}, "responses": len(responded), "response_rate": self._rate(len(responded), count), "quotes": len(quote_cases), "quote_conversion_rate": self._rate(len(quote_cases), count), "orders": len(confirmed), "quote_to_confirmed_rate": self._rate(linked, len(quote_cases)), "amounts": amounts, "flow_stages": stages, "deal_stages": deal_stages, "review_pending": review, "notification_status": notifications, "definitions": {"new_inquiry": "新查询，排除来自同一查询的后续消息（按 message_id 重复）", "first_response": "如果给买家的答复或文件被多次发送给询价。发送的模拟传输也包含在测试计数中，并且应用程序会显示传输。", "quote_conversion": "询价/新询价以及每个订单的最新报价", "quote_to_confirmed": "已确认订单/报价的查询实际上由 quote_id 链接"}}

    def report_dashboard(self, start, end, **a):
        summary = self.analytics_summary(start, end)
        imports = self.s.list("ads_import")
        requested = []
        cursor = date.fromisoformat(start)
        finish = date.fromisoformat(end)
        while cursor <= finish:
            requested.append(cursor.isoformat())
            cursor += timedelta(days=1)
        latest_by_day = {}
        for item in imports:
            coverage = item.get("coverage", {})
            declared_missing = set(coverage.get("missing_dates") or [])
            for row in item.get("daily_spend", []):
                day = row.get("date")
                # A report-declared partial day is not collected merely because
                # one account row happened to be present.
                if day in requested and day not in declared_missing:
                    previous = latest_by_day.get(day)
                    if previous is None or item.get("imported_at", "") > previous[0].get("imported_at", ""):
                        latest_by_day[day] = (item, [])
                    if latest_by_day.get(day, (None,))[0] is item:
                        latest_by_day[day][1].append(row)
        covered = sorted(latest_by_day)
        missing = sorted(set(requested) - set(covered))
        spend = {}
        campaign_days = set()
        product_ids = set()
        for day, (item, rows) in latest_by_day.items():
            campaign_days.update((str(campaign), str(cday)) for campaign, cday in item.get("campaign_days", []) if str(cday) == day)
            product_ids.update(map(str, item.get("product_ids") or []))
            # An export may contain both the site-wide account row and a manual
            # account row.  Select one origin per day/currency, preferring the
            # site-wide source, rather than adding both.
            selected = {}
            def source_rank(row):
                value = str(row.get("source") or "").lower().replace("-", "_")
                return 0 if value in ("all", "all_site", "sitewide", "site_wide", "整个网站") else 1
            for row in sorted(rows, key=source_rank):
                selected.setdefault(row["currency"], row)
            for row in selected.values():
                currency = row["currency"]
                spend[currency] = str(Decimal(spend.get(currency, "0")) + Decimal(row["amount"]))
        cases = [x for x in self.s.list("case") if start <= x.get("created_at", "")[:10] <= end]
        attributed = []
        unverified = []
        for case in cases:
            inquiry_day = case.get("created_at", "")[:10]
            if case.get("campaign_id") is not None and (str(case["campaign_id"]), inquiry_day) in campaign_days:
                attributed.append(case)
            elif any(str(product) in product_ids for product in case.get("product_ids", [])):
                unverified.append(case)
        no_import = not imports
        reason = "no_ads_import" if no_import else ("missing_ads_dates" if missing else None)
        relevant_imports = [item for item in imports if any(row.get("date") in requested for row in item.get("daily_spend", []))]
        newest = relevant_imports[-1] if relevant_imports else {}
        newest_coverage = newest.get("coverage", {})
        campaign_spend = {}
        campaign_rows = []
        # Account and campaign totals must use the same winning import for
        # each date.  Otherwise a corrected overlapping import is added to
        # the stale value and the two dashboard totals contradict each other.
        for day, (item, _rows) in latest_by_day.items():
            campaign_rows.extend(
                row for row in item.get("campaign_daily_spend", [])
                if row.get("date") == day
            )
        for row in campaign_rows:
            currency = row["currency"]
            campaign_spend[currency] = str(Decimal(campaign_spend.get(currency, "0")) + Decimal(row["amount"]))
        raw_table_coverage = newest_coverage.get("table_coverage", {})
        table_coverage = {}
        for name, value in raw_table_coverage.items():
            value = dict(value)
            dates = sorted(set(value.get("covered_dates", [])) & set(requested))
            value["covered_dates"] = dates
            value["missing_dates"] = sorted(set(requested) - set(dates))
            table_coverage[name] = value
        ads = {
            "source": "alibaba-data ads report --json",
            "period": {"start": start, "end": end},
            "report_timezone": imports[-1].get("report_timezone") if imports else "America/Los_Angeles",
            "spend_by_currency": None if no_import else spend,
            "covered_total_by_currency": None if no_import else spend,
            "total_by_currency": None if no_import or missing else spend,
            "campaign_total_by_currency": campaign_spend or None,
            "coverage": {"covered_dates": covered, "missing_dates": requested if no_import else missing, "missing_date_reasons": newest_coverage.get("missing_date_reasons", []), "server_available_until": newest_coverage.get("server_available_until"), "table_coverage": table_coverage, "incomplete": bool(missing), "no_raw_rows": no_import},
            "partial": bool(no_import or missing),
            "reason": reason,
            "attribution": {"attributed": len(attributed), "product_match_unverified": len(unverified), "reason": None if attributed else "没有经过验证的campaign_id和日期依据"},
        }
        summary["ads"] = ads
        summary["timezone_difference"] = "询价以UTC为基准，广告以America/Los_Angeles为基准。" if ads["report_timezone"] != "UTC" else None
        summary["data_links"] = [
            {"from": "询问", "to": "报价", "numerator": summary["quotes"], "denominator": summary["inquiries"]},
            {"from": "报价", "to": "确定订单", "numerator": summary["quote_to_confirmed_rate"]["numerator"], "denominator": summary["quotes"]},
            {"from": "广告", "to": "询问", "numerator": len(attributed), "denominator": None},
            {"from": "广告产品", "to": "询价预估（未确认）", "numerator": len(unverified), "denominator": None},
        ]
        return summary



def call(name, args, audit=None):
    args = dict(args)
    company = args.pop("company_id", None)
    try:
        service = SellerOps(company, create=not (audit and audit.get("access") == "read"), mcp_mode=bool(audit and audit.get("mcp")))
        fn = getattr(service, name, None)
        if not fn or name.startswith("_"):
            raise OpsError("unknown_operation", name)
        output = {"ok": True, "result": fn(**args)}
    except OpsError as e:
        output = {"ok": False, "error": e.error}
    except Exception as e:
        output = {
            "ok": False,
            "error": {
                "code": getattr(e, "code", "invalid_request"),
                "message": str(e),
                "retryable": bool(getattr(e, "retryable", False)),
            },
        }
    audit_target = None
    if audit and company:
        try:
            audit_target = service if "service" in locals() else SellerOps(company, create=False)
            audit_target.s.log_tool_call(
                now(),
                audit["tool_name"],
                audit["area"],
                audit["access"],
                output["ok"],
                None if output["ok"] else output["error"]["code"],
            )
        except Exception:
            pass
    if audit_target is not None and audit_target is not locals().get("service"):
        audit_target.close()
    if "service" in locals():
        service.close()
    return output
