"""Synthetic household for tests. Every name, account and reference here is made up."""

from hearthledger import db, ledger


def new_db():
    conn = db.connect(":memory:")
    db.migrate(conn)
    return conn


def household(conn):
    """Two users, three accounts, one group. Returns a dict of ids."""
    ledger.add_bank(conn, "axis", "Axis Bank")
    ledger.add_bank(conn, "hdfc", "HDFC Bank")
    asha = ledger.add_user(conn, "Asha Test", actor="test")
    ravi = ledger.add_user(conn, "Ravi Test", actor="test")
    asha_axis = ledger.add_account(conn, asha, "axis", "XXXXXX0001", label="Salary", actor="test")
    asha_hdfc = ledger.add_account(conn, asha, "hdfc", "XXXXXX0002", label="Savings", actor="test")
    ravi_axis = ledger.add_account(conn, ravi, "axis", "XXXXXX0003", label="Main", actor="test")
    home = ledger.create_group(conn, "Home", created_by=asha, actor="test")
    ledger.join_group(conn, home, ravi, actor="test")
    return dict(asha=asha, ravi=ravi, asha_axis=asha_axis, asha_hdfc=asha_hdfc,
                ravi_axis=ravi_axis, home=home)


def row(date, amount, narration, balance=None, reference=None, channel=None):
    return {"tx_date": date, "amount": amount, "narration": narration,
            "balance": balance, "reference": reference, "channel": channel}
