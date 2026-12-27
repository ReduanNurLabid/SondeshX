"""A small in-memory stand-in for the parts of Firestore the social jobs use."""
import copy


def _merge(old, new):
    for k, v in new.items():
        if isinstance(v, dict) and v and isinstance(old.get(k), dict):
            _merge(old[k], v)
        else:
            old[k] = copy.deepcopy(v)


class Snap:
    def __init__(self, ref, data):
        self.reference, self.id, self._data, self.exists = ref, ref.id, data, data is not None

    def to_dict(self):
        return copy.deepcopy(self._data)


class Doc:
    def __init__(self, store, id_):
        self.store, self.id = store, id_

    def get(self, transaction=None):
        return Snap(self, self.store.get(self.id))

    def set(self, data, merge=False):
        if merge:
            _merge(self.store.setdefault(self.id, {}), data)
        else:
            self.store[self.id] = copy.deepcopy(data)


class Query:
    def __init__(self, store, tests=(), order=None, n=None):
        self.store, self.tests, self.order, self.n = store, tests, order, n

    def where(self, field=None, op=None, value=None, filter=None):
        if filter is not None:
            field, op, value = filter.field_path, filter.op_string, filter.value
        test = {"==": lambda x: x == value, ">=": lambda x: x is not None and x >= value}[op]
        return Query(self.store, (*self.tests, lambda d: test(d.get(field))), self.order, self.n)

    def order_by(self, field, direction=None):
        return Query(self.store, self.tests, (field, direction == "DESCENDING"), self.n)

    def limit(self, n):
        return Query(self.store, self.tests, self.order, n)

    def select(self, fields):
        return self

    def stream(self):
        docs = [Snap(Doc(self.store, i), d) for i, d in list(self.store.items()) if all(t(d) for t in self.tests)]
        if self.order:
            field, desc = self.order
            docs = sorted((d for d in docs if field in d._data), key=lambda d: d._data[field], reverse=desc)
        return iter(docs[:self.n])


class Collection(Query):
    def document(self, id_):
        return Doc(self.store, id_)


class FakeDB:
    def __init__(self):
        self.data = {}

    def collection(self, name):
        return Collection(self.data.setdefault(name, {}))


def fake_change(db, decide, ref=None):
    """reel_slot._change without the Firestore transaction."""
    ref = ref or db.collection("admin_config").document("reel_slot")
    rec = ref.get().to_dict() or {}
    changes = decide(rec)
    if changes is None:
        return None
    rec.update(changes)
    ref.set(rec)
    return rec
