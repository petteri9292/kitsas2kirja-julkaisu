"""Independent source reader assertions for the test suite."""
from kitsas2kirja import kitsas_reader as reader


def verify(db):
    """Compare model fields back to SELECT * by primary key, including BLOBs."""
    seen = {table: set() for table in reader.FIELDS}
    size = deleted = deleted_lines = 0

    def check(table, item):
        if item.id in seen[table]:
            raise ValueError(f"{table}: sama tunniste kahdesti.")
        seen[table].add(item.id)
        cursor = db.execute(f"SELECT * FROM {table} WHERE id=?", (item.id,))
        row = cursor.fetchone()
        if row is None:
            raise ValueError(f"{table}: lähderivi puuttuu.")
        for column, original in zip(cursor.description, row, strict=True):
            actual = getattr(item, reader.FIELDS[table][column[0]])
            if type(actual) is not type(original) or actual != original:
                raise ValueError(f"{table}.{column[0]} poikkeaa alkuperäisestä.")

    for voucher in reader.iter_vouchers(db):
        check("Tosite", voucher)
        if voucher.status == 0:
            deleted += 1
            deleted_lines += len(voucher.postings)
        for table, children in (("Vienti", voucher.postings), ("Liite", voucher.attachments)):
            for child in children:
                if child.voucher_id != voucher.id:
                    raise ValueError(f"{table}: väärä tosite.")
                check(table, child)
        size += sum(len(f.content) for f in voucher.attachments)
    for key in reader.statement_ids(db):
        item = reader._attachment(db, key)
        check("Liite", item)
        size += len(item.content)
    for table, ids in seen.items():
        if len(ids) != db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]:
            raise ValueError(f"{table}: rivimäärä ei täsmää.")
    return {"tositteet": len(seen["Tosite"]), "viennit": len(seen["Vienti"]),
            "poistetut_tositteet": deleted, "poistettujen_viennit": deleted_lines,
            "liitteet": len(seen["Liite"]), "liitetavut": size}
