"""Document storage abstraction.

The key/value shape is tiny on purpose: a DynamoDB adapter for deployed AWS,
and a thread-safe JSON-file adapter for the local demo and tests. Both expose
the same optimistic update and atomic event-append semantics.
"""

from __future__ import annotations

import copy
import json
import os
import threading
from decimal import Decimal
from pathlib import Path


class StoreConflict(Exception):
    """An optimistic condition or uniqueness constraint failed."""


def _plain(value):
    if isinstance(value, Decimal):
        return int(value)
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def event_key(seq: int) -> str:
    return f"EVT#{seq:010d}"


class MemoryStore:
    """Thread-safe in-memory store with optional JSON file persistence."""

    def __init__(self, path: str | os.PathLike | None = None):
        self.path = Path(path) if path else None
        self._lock = threading.RLock()
        self._items: dict[str, dict] = {}
        self._counters: dict[str, int] = {}
        if self.path and self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                self._items = raw.get("items", {})
                self._counters = {k: int(v) for k, v in raw.get("counters", {}).items()}
            except (OSError, ValueError, TypeError):
                self._items, self._counters = {}, {}

    @staticmethod
    def _key(pk: str, sk: str) -> str:
        return pk + "\x1f" + sk

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps({"items": self._items, "counters": self._counters}), encoding="utf-8")
        os.replace(tmp, self.path)

    @staticmethod
    def _matches(item: dict, expect: dict | None) -> bool:
        for key, value in (expect or {}).items():
            if item.get(key) != value:
                return False
        return True

    def get(self, pk: str, sk: str, consistent: bool = True) -> dict | None:
        with self._lock:
            item = self._items.get(self._key(pk, sk))
            return copy.deepcopy(item)

    def put(self, item: dict, expect_absent: bool = False) -> dict:
        with self._lock:
            key = self._key(item["pk"], item["sk"])
            if expect_absent and key in self._items:
                raise StoreConflict("item already exists")
            stored = copy.deepcopy(item)
            self._items[key] = stored
            self._save()
            return copy.deepcopy(stored)

    def update(
        self,
        pk: str,
        sk: str,
        updates: dict,
        remove: tuple[str, ...] | list[str] = (),
        expect: dict | None = None,
    ) -> dict | None:
        with self._lock:
            key = self._key(pk, sk)
            item = self._items.get(key)
            if item is None:
                return None
            if not self._matches(item, expect):
                raise StoreConflict("condition failed")
            for field in remove:
                item.pop(field, None)
            item.update(copy.deepcopy(updates))
            self._save()
            return copy.deepcopy(item)

    def delete(self, pk: str, sk: str, expect: dict | None = None) -> None:
        with self._lock:
            key = self._key(pk, sk)
            item = self._items.get(key)
            if item is not None and not self._matches(item, expect):
                raise StoreConflict("condition failed")
            self._items.pop(key, None)
            self._save()

    def query(
        self,
        pk: str,
        sk_prefix: str | None = None,
        sk_gt: str | None = None,
        limit: int | None = None,
        ascending: bool = True,
        consistent: bool = False,
    ) -> list[dict]:
        with self._lock:
            rows = [
                copy.deepcopy(item)
                for item in self._items.values()
                if item.get("pk") == pk
                and (sk_prefix is None or str(item.get("sk", "")).startswith(sk_prefix))
                and (sk_gt is None or str(item.get("sk", "")) > sk_gt)
            ]
            rows.sort(key=lambda item: item["sk"], reverse=not ascending)
            return rows[:limit] if limit is not None else rows

    def append_event(self, conversation_id: str, item: dict) -> dict:
        with self._lock:
            pk = "CONV#" + conversation_id
            counter = self._counters.get(pk, 0)
            seq = counter + 1
            event = copy.deepcopy(item)
            event.update({"pk": pk, "sk": event_key(seq), "seq": seq, "conversationId": conversation_id})
            self._items[self._key(pk, event["sk"])] = copy.deepcopy(event)
            self._counters[pk] = seq
            self._save()
            return copy.deepcopy(event)


class DynamoStore:
    """DynamoDB single-table adapter with atomic counters for event order."""

    def __init__(self, table_name: str, client=None):
        import boto3

        resource = client or boto3.resource("dynamodb")
        self.table = resource.Table(table_name)
        self.table_name = table_name
        self.client = self.table.meta.client

    def get(self, pk: str, sk: str, consistent: bool = True) -> dict | None:
        response = self.table.get_item(Key={"pk": pk, "sk": sk}, ConsistentRead=consistent)
        item = response.get("Item")
        return _plain(item) if item else None

    def put(self, item: dict, expect_absent: bool = False) -> dict:
        from botocore.exceptions import ClientError

        kwargs = {"Item": item}
        if expect_absent:
            kwargs["ConditionExpression"] = "attribute_not_exists(pk) AND attribute_not_exists(sk)"
        try:
            self.table.put_item(**kwargs)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise StoreConflict("item already exists") from exc
            raise
        return copy.deepcopy(item)

    def update(
        self,
        pk: str,
        sk: str,
        updates: dict,
        remove: tuple[str, ...] | list[str] = (),
        expect: dict | None = None,
    ) -> dict | None:
        from botocore.exceptions import ClientError

        names: dict[str, str] = {}
        values: dict[str, object] = {}
        sets = []
        for index, (field, value) in enumerate(updates.items()):
            names[f"#u{index}"] = field
            values[f":u{index}"] = value
            sets.append(f"#u{index} = :u{index}")
        removes = []
        for index, field in enumerate(remove):
            names[f"#r{index}"] = field
            removes.append(f"#r{index}")
        expressions = []
        if sets:
            expressions.append("SET " + ", ".join(sets))
        if removes:
            expressions.append("REMOVE " + ", ".join(removes))
        conditions = ["attribute_exists(pk)"]
        for index, (field, value) in enumerate((expect or {}).items()):
            names[f"#e{index}"] = field
            values[f":e{index}"] = value
            conditions.append(f"#e{index} = :e{index}")
        kwargs = {
            "Key": {"pk": pk, "sk": sk},
            "UpdateExpression": " ".join(expressions),
            "ConditionExpression": " AND ".join(conditions),
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": values,
            "ReturnValues": "ALL_NEW",
        }
        try:
            response = self.table.update_item(**kwargs)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise StoreConflict("condition failed") from exc
            raise
        item = response.get("Attributes")
        return _plain(item) if item else None

    def delete(self, pk: str, sk: str, expect: dict | None = None) -> None:
        kwargs = {"Key": {"pk": pk, "sk": sk}}
        if expect:
            names, values, conditions = {}, {}, []
            for index, (field, value) in enumerate(expect.items()):
                names[f"#e{index}"] = field
                values[f":e{index}"] = value
                conditions.append(f"#e{index} = :e{index}")
            kwargs["ConditionExpression"] = " AND ".join(conditions)
            kwargs["ExpressionAttributeNames"] = names
            kwargs["ExpressionAttributeValues"] = values
        self.table.delete_item(**kwargs)

    def query(
        self,
        pk: str,
        sk_prefix: str | None = None,
        sk_gt: str | None = None,
        limit: int | None = None,
        ascending: bool = True,
        consistent: bool = False,
    ) -> list[dict]:
        from boto3.dynamodb.conditions import Key

        condition = Key("pk").eq(pk)
        if sk_prefix is not None:
            condition = condition & Key("sk").begins_with(sk_prefix)
        if sk_gt is not None:
            condition = condition & Key("sk").gt(sk_gt)
        kwargs = {
            "KeyConditionExpression": condition,
            "ScanIndexForward": ascending,
            "ConsistentRead": consistent,
        }
        if limit is not None:
            kwargs["Limit"] = limit
        rows: list[dict] = []
        while True:
            response = self.table.query(**kwargs)
            rows.extend(_plain(item) for item in response.get("Items", []))
            last = response.get("LastEvaluatedKey")
            if not last or limit is not None:
                break
            kwargs["ExclusiveStartKey"] = last
        return rows

    def append_event(self, conversation_id: str, item: dict) -> dict:
        from boto3.dynamodb.types import TypeSerializer
        from botocore.exceptions import ClientError

        serializer = TypeSerializer()
        pk = "CONV#" + conversation_id
        for _ in range(6):
            counter = self.get(pk, "COUNTER", consistent=True)
            seq = (counter or {}).get("nextSeq", 1)
            event = copy.deepcopy(item)
            event.update({"pk": pk, "sk": event_key(seq), "seq": seq, "conversationId": conversation_id})
            put = {
                "TableName": self.table_name,
                "Item": {key: serializer.serialize(value) for key, value in event.items()},
                "ConditionExpression": "attribute_not_exists(pk) AND attribute_not_exists(sk)",
            }
            if counter is None:
                counter_put = {
                    "TableName": self.table_name,
                    "Item": {"pk": {"S": pk}, "sk": {"S": "COUNTER"}, "nextSeq": {"N": str(seq + 1)}},
                    "ConditionExpression": "attribute_not_exists(pk) AND attribute_not_exists(sk)",
                }
                transact = [{"Put": put}, {"Put": counter_put}]
            else:
                counter_update = {
                    "TableName": self.table_name,
                    "Key": {"pk": {"S": pk}, "sk": {"S": "COUNTER"}},
                    "UpdateExpression": "SET nextSeq = :next",
                    "ConditionExpression": "nextSeq = :current",
                    "ExpressionAttributeValues": {":next": {"N": str(seq + 1)}, ":current": {"N": str(seq)}},
                }
                transact = [{"Put": put}, {"Update": counter_update}]
            try:
                self.client.transact_write_items(TransactItems=transact)
                return event
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code", "")
                if code in ("TransactionCanceledException", "TransactionConflictException"):
                    continue
                raise
        raise StoreConflict("could not allocate the next event sequence")
