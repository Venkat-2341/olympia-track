from __future__ import annotations

from html import escape

from fastapi import APIRouter, Form, HTTPException, Query
from fastapi.responses import HTMLResponse

from app.services.iitgn_shard_router import (
    SHARD_COUNT,
    compute_shard_id,
    insert_member,
    lookup_member,
    range_members,
    verify_members,
)


router = APIRouter()


def page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(
        f"""
        <!doctype html>
        <html>
        <head>
          <meta charset="utf-8">
          <meta name="viewport" content="width=device-width, initial-scale=1">
          <title>{escape(title)}</title>
          <style>
            body {{ font-family: Arial, sans-serif; margin: 32px; color: #1f2937; }}
            h1, h2 {{ margin-bottom: 10px; }}
            section {{ margin: 24px 0; padding: 18px; border: 1px solid #d1d5db; border-radius: 8px; }}
            label {{ display: block; margin-top: 10px; font-weight: 600; }}
            input, select {{ padding: 8px; width: min(420px, 100%); margin-top: 4px; }}
            button, a.button {{ display: inline-block; margin-top: 14px; padding: 9px 14px; background: #155e75; color: white; border: 0; border-radius: 6px; text-decoration: none; cursor: pointer; }}
            table {{ border-collapse: collapse; margin-top: 12px; width: 100%; }}
            th, td {{ border: 1px solid #d1d5db; padding: 8px; text-align: left; }}
            th {{ background: #f3f4f6; }}
            code, pre {{ background: #f3f4f6; padding: 3px 5px; border-radius: 4px; }}
            .ok {{ color: #166534; font-weight: 700; }}
            .warn {{ color: #991b1b; font-weight: 700; }}
          </style>
        </head>
        <body>
          <h1>Stava Shard Routing Demo</h1>
          <p>Shard key: <code>MemberID</code>. Routing rule: <code>MemberID % {SHARD_COUNT}</code>.</p>
          <p><a href="/ui/shard-demo">Home</a> | <a href="/ui/shard-demo/verify">Verify shards</a></p>
          {body}
        </body>
        </html>
        """
    )


@router.get("", response_class=HTMLResponse)
def demo_home():
    return page(
        "Shard Demo",
        """
        <section>
          <h2>Add Member Through UI Router</h2>
          <p>This form computes the target shard and inserts into the correct IITGN MySQL port.</p>
          <p>Use a fresh <code>Member ID</code> and a fresh <code>Email</code> each time so the demo does not collide with previous inserts.</p>
          <form method="post" action="/ui/shard-demo/members">
            <label>Member ID</label>
            <input name="member_id" type="number" value="11" required>
            <label>Name</label>
            <input name="name" value="Realtime Route" required>
            <label>Age</label>
            <input name="age" type="number" value="22" min="1" required>
            <label>Email</label>
            <input name="email" value="realtime.route+11.stava@iitgn.ac.in" required>
            <label>Contact Number</label>
            <input name="contact_number" value="9999999911" required>
            <label>Gender</label>
            <select name="gender">
              <option value="M">M</option>
              <option value="F">F</option>
              <option value="O" selected>O</option>
            </select>
            <label>Role</label>
            <select name="role">
              <option value="Player" selected>Player</option>
              <option value="Coach">Coach</option>
              <option value="Admin">Admin</option>
            </select>
            <label>Join Date</label>
            <input name="join_date" type="date" value="2026-04-17" required>
            <button type="submit">Insert Member</button>
          </form>
        </section>

        <section>
          <h2>Point Lookup</h2>
          <form method="get" action="/ui/shard-demo/lookup">
            <label>Member ID</label>
            <input name="member_id" type="number" value="7" required>
            <button type="submit">Route Lookup</button>
          </form>
        </section>

        <section>
          <h2>Range Query</h2>
          <form method="get" action="/ui/shard-demo/range">
            <label>Start Member ID</label>
            <input name="start_id" type="number" value="2" required>
            <label>End Member ID</label>
            <input name="end_id" type="number" value="11" required>
            <button type="submit">Fan Out Range Query</button>
          </form>
        </section>
        """,
    )


@router.post("/members", response_class=HTMLResponse)
def create_member_from_ui(
    member_id: int = Form(...),
    name: str = Form(...),
    age: int = Form(...),
    email: str = Form(...),
    contact_number: str = Form(...),
    gender: str = Form(...),
    role: str = Form("Player"),
    join_date: str = Form(...),
):
    member = {
        "member_id": member_id,
        "name": name,
        "age": age,
        "email": email,
        "contact_number": contact_number,
        "gender": gender,
        "role": role,
        "join_date": join_date,
        "image": None,
    }
    try:
        routing = insert_member(member)
    except Exception as exc:
        return page(
            "Insert Failed",
            f"""
            <section>
              <h2 class="warn">Insert failed</h2>
              <p>{escape(str(exc))}</p>
              <p>If this is a duplicate key error, use a new Member ID.</p>
            </section>
            """,
        )

    return page(
        "Member Inserted",
        f"""
        <section>
          <h2 class="ok">Member inserted through the actual UI router</h2>
          <p>Router calculation: <code>{member_id} % {SHARD_COUNT} = {compute_shard_id(member_id)}</code></p>
          <p>Target shard: <strong>{routing["shard_id"]}</strong></p>
          <p>Target MySQL port: <strong>{routing["port"]}</strong></p>
          <p>Now open phpMyAdmin for that shard and check <code>Stava -> Member -> Browse</code>.</p>
          <p><a class="button" href="/ui/shard-demo/lookup?member_id={member_id}">Lookup inserted member</a></p>
        </section>
        """,
    )


@router.get("/lookup", response_class=HTMLResponse)
def lookup_from_ui(member_id: int = Query(...)):
    result = lookup_member(member_id)
    routing = result["routing"]
    return page(
        "Lookup",
        f"""
        <section>
          <h2>Point Lookup Routed to One Shard</h2>
          <p>Router calculation: <code>{member_id} % {SHARD_COUNT} = {compute_shard_id(member_id)}</code></p>
          <p>Queried shard: <strong>{routing["shard_id"]}</strong>, port <strong>{routing["port"]}</strong></p>
          {rows_table(result["rows"])}
        </section>
        """,
    )


@router.get("/range", response_class=HTMLResponse)
def range_from_ui(start_id: int = Query(...), end_id: int = Query(...)):
    if start_id > end_id:
        raise HTTPException(status_code=400, detail="start_id must be <= end_id")
    result = range_members(start_id, end_id)
    summaries = "".join(
        f"<li>Shard {item['shard_id']} on port {item['port']}: {item['count']} row(s)</li>"
        for item in result["summaries"]
    )
    return page(
        "Range Query",
        f"""
        <section>
          <h2>Range Query Fan-Out</h2>
          <p>Request: <code>MemberID BETWEEN {start_id} AND {end_id}</code></p>
          <p>Hash partitioning does not preserve ranges, so the router queries all shards and merges the result.</p>
          <ul>{summaries}</ul>
          <h3>Merged Result</h3>
          {rows_table(result["rows"])}
        </section>
        """,
    )


@router.get("/verify", response_class=HTMLResponse)
def verify_from_ui():
    result = verify_members()
    placement_status = "PASS" if not result["placement_errors"] else "FAIL"
    duplicate_status = "PASS" if not result["duplicates"] else "FAIL"
    return page(
        "Verify Shards",
        f"""
        <section>
          <h2>Shard Verification</h2>
          <p>Total Member rows across shards: <strong>{result["total_rows"]}</strong></p>
          <p>Unique MemberID values: <strong>{result["unique_member_ids"]}</strong></p>
          <p>Placement check: <strong>{placement_status}</strong></p>
          <p>Duplicate check: <strong>{duplicate_status}</strong></p>
        </section>
        """,
    )


def rows_table(rows: list[dict]) -> str:
    if not rows:
        return "<p>No rows found.</p>"
    body = "".join(
        "<tr>"
        f"<td>{row['MemberID']}</td>"
        f"<td>{escape(str(row['Name']))}</td>"
        f"<td>{row['shard_id']}</td>"
        f"<td>{row['port']}</td>"
        f"<td>{row['expected_shard']}</td>"
        "</tr>"
        for row in rows
    )
    return f"""
    <table>
      <thead>
        <tr><th>MemberID</th><th>Name</th><th>Actual Shard</th><th>Port</th><th>Expected Shard</th></tr>
      </thead>
      <tbody>{body}</tbody>
    </table>
    """
