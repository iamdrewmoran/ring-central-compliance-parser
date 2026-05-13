#!/usr/bin/env python3
"""
RingCentral Compliance Export Parser
=====================================
Parses RingCentral Team Messaging compliance export zip files,
filters data by a subject's user ID, and generates a PDF report
for Legal review. Supports multiple export zips with merge or
separate report modes.

Usage:
    python rc_compliance_parser.py <export_zip(s)> -s <subject_user_id> [options]

Examples:

    Single Zip Usage (subject only)
    python rc_compliance_parser.py ./export.zip -s 62288329016

    Single Zip Usage (subject within specific chat group)
    python rc_compliance_parser.py ./export.zip -s 62288329016 -c chat_abc123

    Direct Messages Only (between two subjects)
    python rc_compliance_parser.py export.zip -s 62288329016 --with 73399440027 --direct-only
    
    Multiple Zip Usage (subject only, separate reports)
    python rc_compliance_parser.py export1.zip export2.zip export3.zip -s 62288329016
    
    Multiple Zip Usage (subject only, merged reports)
    python rc_compliance_parser.py export1.zip export2.zip export3.zip -s 62288329016 --merge
    
    Everything Combined (subject and chat id, single report)
    python rc_compliance_parser.py export1.zip export2.zip -s 62288329016 -c chat_abc123 --merge -o ./reports
"""

import argparse
import json
import os
import sys
import zipfile
import tempfile
import shutil
from datetime import datetime, timezone
from pathlib import Path
from collections import defaultdict

# --- PDF generation imports ---
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, PageBreak, Table, TableStyle,
    HRFlowable, KeepTogether
)


# =============================================================================
# DATA LOADING
# =============================================================================

def load_json_files_from_folder(extract_dir: str, folder_name: str) -> list[dict]:
    """Load and merge all JSON record files from a folder within the export."""
    folder_path = os.path.join(extract_dir, folder_name)
    all_records = []

    if not os.path.isdir(folder_path):
        return all_records

    json_files = sorted(
        f for f in os.listdir(folder_path) if f.endswith(".json")
    )

    for filename in json_files:
        filepath = os.path.join(folder_path, filename)
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and "records" in data:
                    all_records.extend(data["records"])
                elif isinstance(data, list):
                    all_records.extend(data)
        except (json.JSONDecodeError, IOError) as e:
            print(f"  [WARNING] Could not parse {filepath}: {e}")

    return all_records


def load_request_info(extract_dir: str) -> dict:
    """Load request_info.json from the export root."""
    filepath = os.path.join(extract_dir, "request_info.json")
    if os.path.isfile(filepath):
        with open(filepath, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def load_all_export_data(extract_dir: str) -> dict:
    """Load all data from the extracted compliance export."""
    print("Loading export data...")

    data = {
        "request_info": load_request_info(extract_dir),
        "chats": load_json_files_from_folder(extract_dir, "chats"),
        "members": load_json_files_from_folder(extract_dir, "members"),
        "guests": load_json_files_from_folder(extract_dir, "guests"),
        "posts": load_json_files_from_folder(extract_dir, "posts"),
        "events": load_json_files_from_folder(extract_dir, "events"),
        "tasks": load_json_files_from_folder(extract_dir, "tasks"),
        "notes": load_json_files_from_folder(extract_dir, "notes"),
        "files": load_json_files_from_folder(extract_dir, "files"),
    }

    print(f"  Loaded: {len(data['chats'])} chats, {len(data['members'])} members, "
          f"{len(data['guests'])} guests, {len(data['posts'])} posts, "
          f"{len(data['events'])} events, {len(data['tasks'])} tasks, "
          f"{len(data['notes'])} notes, {len(data['files'])} files")

    return data


# =============================================================================
# INDEX BUILDING & FILTERING
# =============================================================================

def build_person_lookup(members: list[dict], guests: list[dict]) -> dict:
    """Build a lookup dict: user_id -> display name and info."""
    lookup = {}
    for m in members:
        uid = m.get("id", "")
        first = m.get("firstName", "")
        last = m.get("lastName", "")
        email = m.get("email", "")
        name = f"{first} {last}".strip() or email or uid
        lookup[uid] = {
            "name": name,
            "email": email,
            "firstName": first,
            "lastName": last,
            "type": "member",
            "deactivated": m.get("deactivated", False),
        }
    for g in guests:
        uid = g.get("id", "")
        first = g.get("firstName", "")
        last = g.get("lastName", "")
        email = g.get("email", "")
        name = f"{first} {last}".strip() or email or uid
        lookup[uid] = {
            "name": name,
            "email": email,
            "firstName": first,
            "lastName": last,
            "type": "guest",
            "deactivated": g.get("deactivated", False),
        }
    return lookup


def resolve_name(person_lookup: dict, user_id: str) -> str:
    """Resolve a user ID to a display name."""
    if user_id in person_lookup:
        return person_lookup[user_id]["name"]
    return f"[Unknown User: {user_id}]"


def build_chat_lookup(chats: list[dict]) -> dict:
    """Build a lookup dict: chat_id -> chat info."""
    return {c["id"]: c for c in chats if "id" in c}


def find_subject_chats(chats: list[dict], subject_id: str) -> list[dict]:
    """Find all chats where the subject is a member."""
    subject_chats = []
    for chat in chats:
        member_ids = chat.get("memberIds", [])
        guest_ids = chat.get("guestIds", [])
        all_participants = set(member_ids) | set(guest_ids)
        if subject_id in all_participants:
            subject_chats.append(chat)
    return subject_chats


def filter_posts_by_chats(posts: list[dict], chat_ids: set[str]) -> list[dict]:
    """Filter posts to only those in the given chat IDs."""
    return [p for p in posts if p.get("chatId") in chat_ids]


def filter_by_chat_ids(records: list[dict], chat_ids: set[str]) -> list[dict]:
    """Filter records (tasks, notes, events, files) that reference any of the given chat IDs."""
    filtered = []
    for r in records:
        record_chats = set(r.get("chatIds", []))
        if record_chats & chat_ids:
            filtered.append(r)
    return filtered


def filter_tasks_by_subject(tasks: list[dict], subject_id: str, chat_ids: set[str]) -> list[dict]:
    """Filter tasks that are in subject's chats OR assigned to the subject."""
    filtered = []
    for t in tasks:
        task_chats = set(t.get("chatIds", []))
        assignee_ids = {a.get("id") for a in t.get("assignees", [])}
        creator_id = t.get("creator", {}).get("id", "")

        if (task_chats & chat_ids) or (subject_id in assignee_ids) or (creator_id == subject_id):
            filtered.append(t)
    return filtered


def format_datetime(dt_str: str) -> str:
    """Format an ISO datetime string to a human-readable format."""
    if not dt_str:
        return "N/A"
    try:
        dt = datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M:%S UTC")
    except (ValueError, TypeError):
        return dt_str


def format_file_size(size_bytes: int) -> str:
    """Format file size in human-readable form."""
    if not size_bytes:
        return "Unknown"
    for unit in ["B", "KB", "MB", "GB"]:
        if size_bytes < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.1f} TB"


def get_chat_display_name(chat: dict, person_lookup: dict) -> str:
    """Get a human-readable name for a chat."""
    chat_type = chat.get("Type", chat.get("type", "Unknown"))
    name = chat.get("name", "")

    if name:
        return f"{name} ({chat_type})"

    # For Direct/Personal chats without a name, list the participants
    if chat_type in ("Direct", "Personal"):
        member_ids = chat.get("memberIds", [])
        names = [resolve_name(person_lookup, mid) for mid in member_ids[:4]]
        participant_str = ", ".join(names)
        if len(member_ids) > 4:
            participant_str += f" +{len(member_ids) - 4} more"
        return f"{chat_type}: {participant_str}"

    return f"{chat_type} Chat ({chat.get('id', 'unknown')})"


# =============================================================================
# PDF REPORT GENERATION
# =============================================================================

def escape_xml(text: str) -> str:
    """Escape text for safe use in ReportLab Paragraph XML."""
    if not text:
        return ""
    text = str(text)
    text = text.replace("&", "&amp;")
    text = text.replace("<", "&lt;")
    text = text.replace(">", "&gt;")
    text = text.replace('"', "&quot;")
    text = text.replace("'", "&apos;")
    return text


def create_styles() -> dict:
    """Create custom paragraph styles for the report."""
    base = getSampleStyleSheet()

    styles = {
        "title": ParagraphStyle(
            "CustomTitle",
            parent=base["Title"],
            fontSize=22,
            spaceAfter=6,
            textColor=HexColor("#1a1a2e"),
        ),
        "subtitle": ParagraphStyle(
            "CustomSubtitle",
            parent=base["Normal"],
            fontSize=12,
            spaceAfter=20,
            textColor=HexColor("#555555"),
            alignment=TA_CENTER,
        ),
        "heading1": ParagraphStyle(
            "CustomH1",
            parent=base["Heading1"],
            fontSize=16,
            spaceBefore=20,
            spaceAfter=10,
            textColor=HexColor("#1a1a2e"),
            borderWidth=1,
            borderColor=HexColor("#1a1a2e"),
            borderPadding=(0, 0, 4, 0),
        ),
        "heading2": ParagraphStyle(
            "CustomH2",
            parent=base["Heading2"],
            fontSize=13,
            spaceBefore=14,
            spaceAfter=6,
            textColor=HexColor("#2d3436"),
        ),
        "heading3": ParagraphStyle(
            "CustomH3",
            parent=base["Heading3"],
            fontSize=11,
            spaceBefore=10,
            spaceAfter=4,
            textColor=HexColor("#636e72"),
        ),
        "normal": ParagraphStyle(
            "CustomNormal",
            parent=base["Normal"],
            fontSize=9,
            leading=12,
            spaceAfter=4,
        ),
        "message": ParagraphStyle(
            "MessageStyle",
            parent=base["Normal"],
            fontSize=9,
            leading=12,
            leftIndent=12,
            spaceAfter=2,
        ),
        "message_meta": ParagraphStyle(
            "MessageMeta",
            parent=base["Normal"],
            fontSize=8,
            leading=10,
            leftIndent=12,
            textColor=HexColor("#636e72"),
            spaceAfter=1,
        ),
        "subject_highlight": ParagraphStyle(
            "SubjectHighlight",
            parent=base["Normal"],
            fontSize=9,
            leading=12,
            leftIndent=12,
            spaceAfter=2,
            backColor=HexColor("#fff3cd"),
        ),
        "footer": ParagraphStyle(
            "FooterStyle",
            parent=base["Normal"],
            fontSize=7,
            textColor=HexColor("#999999"),
            alignment=TA_CENTER,
        ),
        "toc_item": ParagraphStyle(
            "TOCItem",
            parent=base["Normal"],
            fontSize=10,
            leading=16,
            leftIndent=20,
        ),
        "label": ParagraphStyle(
            "LabelStyle",
            parent=base["Normal"],
            fontSize=9,
            textColor=HexColor("#636e72"),
        ),
        "value": ParagraphStyle(
            "ValueStyle",
            parent=base["Normal"],
            fontSize=10,
            fontName="Helvetica-Bold",
        ),
        "deleted": ParagraphStyle(
            "DeletedStyle",
            parent=base["Normal"],
            fontSize=9,
            leading=12,
            leftIndent=12,
            spaceAfter=2,
            textColor=HexColor("#cc0000"),
            fontName="Helvetica-Oblique",
        ),
        "correspondent_highlight": ParagraphStyle(
            "CorrespondentHighlight",
            parent=base["Normal"],
            fontSize=9,
            leading=12,
            leftIndent=12,
            spaceAfter=2,
            backColor=HexColor("#d4edfc"),
        ),
    }
    return styles


def add_cover_page(story: list, styles: dict, subject_info: dict, request_info: dict,
                   subject_id: str, stats: dict, export_filename: str,
                   with_id: str = None, with_info: dict = None):
    """Add a cover page to the report."""
    story.append(Spacer(1, 1.5 * inch))
    story.append(Paragraph("CONFIDENTIAL", ParagraphStyle(
        "Confidential", parent=styles["normal"],
        fontSize=11, textColor=HexColor("#cc0000"),
        alignment=TA_CENTER, fontName="Helvetica-Bold",
    )))
    story.append(Spacer(1, 0.3 * inch))
    story.append(Paragraph("RingCentral Compliance Export", styles["title"]))
    report_type = "Correspondence Report" if with_id else "Investigation Report"
    story.append(Paragraph(report_type, styles["subtitle"]))
    story.append(HRFlowable(width="60%", color=HexColor("#1a1a2e"), thickness=2))
    story.append(Spacer(1, 0.4 * inch))

    # Subject info table
    subject_name = subject_info.get("name", "Unknown") if subject_info else "Unknown"
    subject_email = subject_info.get("email", "N/A") if subject_info else "N/A"

    time_from = format_datetime(request_info.get("timeFrom", ""))
    time_to = format_datetime(request_info.get("timeTo", ""))
    # Handle nested "specific" field in newer API responses
    if not time_from or time_from == "N/A":
        specific = request_info.get("specific", {})
        time_from = format_datetime(specific.get("timeFrom", ""))
        time_to = format_datetime(specific.get("timeTo", ""))

    info_data = [
        ["Subject Name:", subject_name],
        ["Subject User ID:", subject_id],
        ["Subject Email:", subject_email],
    ]

    if with_id and with_info:
        corr_name = with_info.get("name", "Unknown")
        corr_email = with_info.get("email", "N/A")
        info_data.extend([
            ["", ""],  # spacer row
            ["Correspondent Name:", corr_name],
            ["Correspondent User ID:", with_id],
            ["Correspondent Email:", corr_email],
        ])

    info_data.extend([
        ["", ""],  # spacer row
        ["Export Period:", f"{time_from}  to  {time_to}"],
        ["Source File:", escape_xml(export_filename)],
        ["Report Generated:", datetime.now(tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")],
    ])

    info_table = Table(info_data, colWidths=[1.8 * inch, 4.2 * inch])
    info_table.setStyle(TableStyle([
        ("FONT", (0, 0), (0, -1), "Helvetica-Bold", 9),
        ("FONT", (1, 0), (1, -1), "Helvetica", 9),
        ("TEXTCOLOR", (0, 0), (0, -1), HexColor("#636e72")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(info_table)
    story.append(Spacer(1, 0.4 * inch))

    # Summary statistics
    story.append(Paragraph("Export Summary", styles["heading2"]))
    stats_data = [
        ["Chats involving subject:", str(stats.get("chats", 0))],
        ["Total messages in those chats:", str(stats.get("posts", 0))],
        ["Messages sent by subject:", str(stats.get("posts_by_subject", 0))],
    ]
    if with_id:
        stats_data.append(
            ["Messages sent by correspondent:", str(stats.get("posts_by_correspondent", 0))]
        )
    stats_data.extend([
        ["Tasks involving subject:", str(stats.get("tasks", 0))],
        ["Notes involving subject:", str(stats.get("notes", 0))],
        ["Events involving subject:", str(stats.get("events", 0))],
        ["Files referenced:", str(stats.get("files", 0))],
    ])
    stats_table = Table(stats_data, colWidths=[2.5 * inch, 2 * inch])
    stats_table.setStyle(TableStyle([
        ("FONT", (0, 0), (0, -1), "Helvetica", 9),
        ("FONT", (1, 0), (1, -1), "Helvetica-Bold", 9),
        ("TEXTCOLOR", (0, 0), (0, -1), HexColor("#636e72")),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(stats_table)
    story.append(PageBreak())


def add_section_by_chat(story: list, styles: dict, subject_chats: list[dict],
                        filtered_posts: list[dict], person_lookup: dict,
                        subject_id: str, with_id: str = None):
    """Add Section: Conversations organized by chat."""
    story.append(Paragraph("Section 1: Conversations by Chat", styles["heading1"]))

    if with_id:
        desc = (
            "Messages are grouped by chat/conversation and displayed in chronological order. "
            "Messages sent by the subject are highlighted in <b>yellow</b>. "
            "Messages sent by the correspondent are highlighted in <b>blue</b>."
        )
    else:
        desc = (
            "Messages are grouped by chat/conversation and displayed in chronological order. "
            "Messages sent by the investigation subject are highlighted."
        )
    story.append(Paragraph(desc, styles["normal"]))
    story.append(Spacer(1, 8))

    # Index posts by chatId
    posts_by_chat = defaultdict(list)
    for p in filtered_posts:
        posts_by_chat[p.get("chatId", "unknown")].append(p)

    for chat in sorted(subject_chats, key=lambda c: c.get("name", c.get("id", ""))):
        chat_id = chat.get("id", "")
        chat_name = get_chat_display_name(chat, person_lookup)
        chat_type = chat.get("Type", chat.get("type", "Unknown"))
        member_count = chat.get("totalMemberCount", len(chat.get("memberIds", [])))

        story.append(Paragraph(escape_xml(chat_name), styles["heading2"]))

        # Chat metadata
        meta_parts = [
            f"Type: {chat_type}",
            f"Members: {member_count}",
            f"Status: {chat.get('status', 'N/A')}",
        ]
        if chat.get("description"):
            meta_parts.append(f"Description: {chat['description']}")
        story.append(Paragraph(escape_xml(" | ".join(meta_parts)), styles["message_meta"]))

        # Member list
        member_ids = chat.get("memberIds", [])
        if member_ids:
            member_names = [resolve_name(person_lookup, mid) for mid in member_ids]
            story.append(Paragraph(
                f"<b>Participants:</b> {escape_xml(', '.join(member_names))}",
                styles["message_meta"]
            ))

        story.append(Spacer(1, 6))

        # Posts for this chat
        chat_posts = posts_by_chat.get(chat_id, [])
        chat_posts.sort(key=lambda p: p.get("creationTime", ""))

        if not chat_posts:
            story.append(Paragraph("<i>No messages in this chat during the export period.</i>",
                                   styles["message"]))
        else:
            for post in chat_posts:
                creator_id = post.get("creator", {}).get("id", "")
                sender_name = resolve_name(person_lookup, creator_id)
                timestamp = format_datetime(post.get("creationTime", ""))
                text = post.get("text", "")
                is_deleted = post.get("deleted", False)
                is_subject = (creator_id == subject_id)
                is_correspondent = (with_id and creator_id == with_id)

                # Sender & timestamp line
                sender_prefix = ">>> " if (is_subject or is_correspondent) else ""
                if is_subject:
                    sender_suffix = " [SUBJECT]"
                elif is_correspondent:
                    sender_suffix = " [CORRESPONDENT]"
                else:
                    sender_suffix = ""
                meta_line = f"{sender_prefix}<b>{escape_xml(sender_name)}</b>{sender_suffix} &mdash; {escape_xml(timestamp)}"
                story.append(Paragraph(meta_line, styles["message_meta"]))

                # Message body
                if is_deleted:
                    story.append(Paragraph("[Message deleted]", styles["deleted"]))
                elif text:
                    if is_subject:
                        style = styles["subject_highlight"]
                    elif is_correspondent:
                        style = styles["correspondent_highlight"]
                    else:
                        style = styles["message"]
                    story.append(Paragraph(escape_xml(text), style))
                else:
                    story.append(Paragraph("<i>[No text content]</i>", styles["message"]))

                # Attachments
                attachments = post.get("attachments", [])
                if attachments:
                    att_strs = [f"{a.get('type', 'Unknown')}: {a.get('id', 'N/A')}" for a in attachments]
                    story.append(Paragraph(
                        f"<i>Attachments: {escape_xml(', '.join(att_strs))}</i>",
                        styles["message_meta"]
                    ))

                story.append(Spacer(1, 3))

        story.append(HRFlowable(width="100%", color=HexColor("#e0e0e0"), thickness=0.5))
        story.append(Spacer(1, 4))

    story.append(PageBreak())


def add_section_chronological(story: list, styles: dict, filtered_posts: list[dict],
                              person_lookup: dict, chat_lookup: dict, subject_id: str,
                              with_id: str = None):
    """Add Section: Flat chronological view of all messages."""
    story.append(Paragraph("Section 2: All Messages (Chronological)", styles["heading1"]))

    if with_id:
        desc = (
            "All messages across shared chats, sorted by timestamp. "
            "Subject messages are highlighted in <b>yellow</b>, "
            "correspondent messages in <b>blue</b>."
        )
    else:
        desc = (
            "All messages across all of the subject's chats, sorted by timestamp. "
            "Messages sent by the investigation subject are highlighted."
        )
    story.append(Paragraph(desc, styles["normal"]))
    story.append(Spacer(1, 8))

    sorted_posts = sorted(filtered_posts, key=lambda p: p.get("creationTime", ""))

    current_date = None
    for post in sorted_posts:
        creator_id = post.get("creator", {}).get("id", "")
        sender_name = resolve_name(person_lookup, creator_id)
        timestamp = format_datetime(post.get("creationTime", ""))
        text = post.get("text", "")
        is_deleted = post.get("deleted", False)
        is_subject = (creator_id == subject_id)
        is_correspondent = (with_id and creator_id == with_id)
        chat_id = post.get("chatId", "")

        # Date separator
        try:
            post_date = post.get("creationTime", "")[:10]
        except (TypeError, IndexError):
            post_date = None

        if post_date and post_date != current_date:
            current_date = post_date
            story.append(Spacer(1, 8))
            story.append(HRFlowable(width="100%", color=HexColor("#1a1a2e"), thickness=1))
            story.append(Paragraph(f"<b>{escape_xml(current_date)}</b>", styles["heading3"]))

        # Chat context
        chat = chat_lookup.get(chat_id, {})
        chat_name = get_chat_display_name(chat, person_lookup) if chat else f"Chat {chat_id}"

        if is_subject:
            sender_suffix = " [SUBJECT]"
        elif is_correspondent:
            sender_suffix = " [CORRESPONDENT]"
        else:
            sender_suffix = ""
        meta_line = (
            f"<b>{escape_xml(sender_name)}</b>{sender_suffix} "
            f"in <i>{escape_xml(chat_name)}</i> &mdash; {escape_xml(timestamp)}"
        )
        story.append(Paragraph(meta_line, styles["message_meta"]))

        if is_deleted:
            story.append(Paragraph("[Message deleted]", styles["deleted"]))
        elif text:
            if is_subject:
                style = styles["subject_highlight"]
            elif is_correspondent:
                style = styles["correspondent_highlight"]
            else:
                style = styles["message"]
            story.append(Paragraph(escape_xml(text), style))
        else:
            story.append(Paragraph("<i>[No text content]</i>", styles["message"]))

        story.append(Spacer(1, 3))

    story.append(PageBreak())


def add_section_tasks_notes_events(story: list, styles: dict,
                                   filtered_tasks: list[dict],
                                   filtered_notes: list[dict],
                                   filtered_events: list[dict],
                                   person_lookup: dict, chat_lookup: dict,
                                   subject_id: str):
    """Add Section: Tasks, Notes, and Events involving the subject."""
    story.append(Paragraph("Section 3: Tasks, Notes, and Events", styles["heading1"]))
    story.append(Paragraph(
        "Tasks, notes, and calendar events associated with the subject's chats or "
        "directly involving the subject.",
        styles["normal"]
    ))
    story.append(Spacer(1, 8))

    # --- Tasks ---
    story.append(Paragraph("Tasks", styles["heading2"]))
    if not filtered_tasks:
        story.append(Paragraph("<i>No tasks found.</i>", styles["normal"]))
    else:
        for task in sorted(filtered_tasks, key=lambda t: t.get("creationTime", "")):
            creator_name = resolve_name(person_lookup, task.get("creator", {}).get("id", ""))
            assignee_names = [
                resolve_name(person_lookup, a.get("id", ""))
                for a in task.get("assignees", [])
            ]
            is_creator = task.get("creator", {}).get("id", "") == subject_id
            is_assignee = subject_id in {a.get("id", "") for a in task.get("assignees", [])}
            role_tags = []
            if is_creator:
                role_tags.append("CREATED BY SUBJECT")
            if is_assignee:
                role_tags.append("ASSIGNED TO SUBJECT")
            role_str = f" [{', '.join(role_tags)}]" if role_tags else ""

            story.append(Paragraph(
                f"<b>{escape_xml(task.get('subject', 'Untitled Task'))}</b>{role_str}",
                styles["message"]
            ))
            meta_parts = [
                f"Status: {task.get('status', 'N/A')}",
                f"Created: {format_datetime(task.get('creationTime', ''))}",
                f"Creator: {escape_xml(creator_name)}",
            ]
            if task.get("dueDate"):
                meta_parts.append(f"Due: {format_datetime(task['dueDate'])}")
            if assignee_names:
                meta_parts.append(f"Assignees: {escape_xml(', '.join(assignee_names))}")

            story.append(Paragraph(escape_xml(" | ".join(meta_parts)), styles["message_meta"]))

            if task.get("description"):
                story.append(Paragraph(escape_xml(task["description"]), styles["message"]))
            story.append(Spacer(1, 4))

    story.append(Spacer(1, 10))

    # --- Notes ---
    story.append(Paragraph("Notes", styles["heading2"]))
    if not filtered_notes:
        story.append(Paragraph("<i>No notes found.</i>", styles["normal"]))
    else:
        for note in sorted(filtered_notes, key=lambda n: n.get("creationTime", "")):
            creator_name = resolve_name(person_lookup, note.get("creator", {}).get("id", ""))
            is_creator = note.get("creator", {}).get("id", "") == subject_id
            role_str = " [CREATED BY SUBJECT]" if is_creator else ""

            story.append(Paragraph(
                f"<b>{escape_xml(note.get('title', 'Untitled Note'))}</b>{role_str}",
                styles["message"]
            ))
            meta_parts = [
                f"Status: {note.get('status', 'N/A')}",
                f"Created: {format_datetime(note.get('creationTime', ''))}",
                f"Creator: {escape_xml(creator_name)}",
            ]
            story.append(Paragraph(escape_xml(" | ".join(meta_parts)), styles["message_meta"]))

            body = note.get("body", "")
            if body:
                # Truncate very long note bodies for readability
                if len(body) > 2000:
                    body = body[:2000] + "... [TRUNCATED]"
                story.append(Paragraph(escape_xml(body), styles["message"]))
            story.append(Spacer(1, 4))

    story.append(Spacer(1, 10))

    # --- Events ---
    story.append(Paragraph("Events", styles["heading2"]))
    if not filtered_events:
        story.append(Paragraph("<i>No events found.</i>", styles["normal"]))
    else:
        for event in sorted(filtered_events, key=lambda e: e.get("startTime", e.get("creationTime", ""))):
            creator_name = resolve_name(person_lookup, event.get("creator", {}).get("id", ""))
            is_creator = event.get("creator", {}).get("id", "") == subject_id
            role_str = " [CREATED BY SUBJECT]" if is_creator else ""

            story.append(Paragraph(
                f"<b>{escape_xml(event.get('subject', 'Untitled Event'))}</b>{role_str}",
                styles["message"]
            ))
            meta_parts = [
                f"Start: {format_datetime(event.get('startTime', ''))}",
                f"End: {format_datetime(event.get('endTime', ''))}",
                f"Creator: {escape_xml(creator_name)}",
            ]
            if event.get("location"):
                meta_parts.append(f"Location: {event['location']}")

            story.append(Paragraph(escape_xml(" | ".join(meta_parts)), styles["message_meta"]))

            if event.get("description"):
                story.append(Paragraph(escape_xml(event["description"]), styles["message"]))
            story.append(Spacer(1, 4))

    story.append(PageBreak())


def add_section_file_catalog(story: list, styles: dict, filtered_files: list[dict],
                             person_lookup: dict, chat_lookup: dict):
    """Add Section: File catalog."""
    story.append(Paragraph("Section 4: File Catalog", styles["heading1"]))
    story.append(Paragraph(
        "All files referenced in the subject's chats. These are metadata entries only; "
        "actual file content must be retrieved separately via the RingCentral API using the "
        "contentUri if needed.",
        styles["normal"]
    ))
    story.append(Spacer(1, 8))

    if not filtered_files:
        story.append(Paragraph("<i>No files found.</i>", styles["normal"]))
    else:
        # Table header
        table_data = [["File Name", "Size", "Creator", "Created", "Chat(s)"]]

        for f in sorted(filtered_files, key=lambda x: x.get("creationTime", "")):
            fname = f.get("name", "Unknown")
            fsize = format_file_size(f.get("size", 0))
            creator = resolve_name(person_lookup, f.get("creator", {}).get("id", ""))
            created = format_datetime(f.get("creationTime", ""))
            chat_names = []
            for cid in f.get("chatIds", []):
                chat = chat_lookup.get(cid, {})
                if chat:
                    chat_names.append(get_chat_display_name(chat, person_lookup))
                else:
                    chat_names.append(cid)

            table_data.append([
                Paragraph(escape_xml(fname), styles["normal"]),
                fsize,
                Paragraph(escape_xml(creator), styles["normal"]),
                created[:10] if len(created) > 10 else created,
                Paragraph(escape_xml(", ".join(chat_names)[:80]), styles["normal"]),
            ])

        file_table = Table(table_data, colWidths=[1.8 * inch, 0.7 * inch, 1.2 * inch, 1.0 * inch, 2.0 * inch])
        file_table.setStyle(TableStyle([
            # Header row
            ("BACKGROUND", (0, 0), (-1, 0), HexColor("#1a1a2e")),
            ("TEXTCOLOR", (0, 0), (-1, 0), HexColor("#ffffff")),
            ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 8),
            ("FONT", (0, 1), (-1, -1), "Helvetica", 8),
            # Grid
            ("GRID", (0, 0), (-1, -1), 0.5, HexColor("#cccccc")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            # Alternating row colors
            *[("BACKGROUND", (0, i), (-1, i), HexColor("#f8f9fa"))
              for i in range(2, len(table_data), 2)],
        ]))
        story.append(file_table)


def add_page_footer(canvas_obj, doc):
    """Add a footer to each page."""
    canvas_obj.saveState()
    canvas_obj.setFont("Helvetica", 7)
    canvas_obj.setFillColor(HexColor("#999999"))
    canvas_obj.drawCentredString(
        letter[0] / 2, 0.5 * inch,
        f"CONFIDENTIAL — RingCentral Compliance Export Report — Page {doc.page}"
    )
    canvas_obj.restoreState()


def generate_pdf_report(output_path: str, subject_id: str, subject_info: dict,
                        request_info: dict, subject_chats: list[dict],
                        filtered_posts: list[dict], filtered_tasks: list[dict],
                        filtered_notes: list[dict], filtered_events: list[dict],
                        filtered_files: list[dict], person_lookup: dict,
                        chat_lookup: dict, export_filename: str,
                        with_id: str = None, with_info: dict = None):
    """Generate the full PDF report."""
    print(f"Generating PDF report: {output_path}")

    doc = SimpleDocTemplate(
        output_path,
        pagesize=letter,
        leftMargin=0.6 * inch,
        rightMargin=0.6 * inch,
        topMargin=0.7 * inch,
        bottomMargin=0.8 * inch,
    )

    styles = create_styles()
    story = []

    # Statistics for cover page
    posts_by_subject = [p for p in filtered_posts
                        if p.get("creator", {}).get("id", "") == subject_id]
    stats = {
        "chats": len(subject_chats),
        "posts": len(filtered_posts),
        "posts_by_subject": len(posts_by_subject),
        "tasks": len(filtered_tasks),
        "notes": len(filtered_notes),
        "events": len(filtered_events),
        "files": len(filtered_files),
    }
    if with_id:
        posts_by_correspondent = [p for p in filtered_posts
                                  if p.get("creator", {}).get("id", "") == with_id]
        stats["posts_by_correspondent"] = len(posts_by_correspondent)

    # Build report sections
    add_cover_page(story, styles, subject_info, request_info, subject_id, stats,
                   export_filename, with_id, with_info)
    add_section_by_chat(story, styles, subject_chats, filtered_posts, person_lookup,
                        subject_id, with_id)
    add_section_chronological(story, styles, filtered_posts, person_lookup, chat_lookup,
                              subject_id, with_id)
    add_section_tasks_notes_events(story, styles, filtered_tasks, filtered_notes,
                                   filtered_events, person_lookup, chat_lookup, subject_id)
    add_section_file_catalog(story, styles, filtered_files, person_lookup, chat_lookup)

    # Build the PDF
    doc.build(story, onFirstPage=add_page_footer, onLaterPages=add_page_footer)
    print(f"  PDF report generated successfully: {output_path}")


# =============================================================================
# MAIN ORCHESTRATION
# =============================================================================

def extract_and_load_zip(zip_path: str) -> dict:
    """Extract a single zip file and load all its data. Returns data dict and temp dir."""
    zip_path = os.path.abspath(zip_path)

    if not os.path.isfile(zip_path):
        print(f"ERROR: Export zip file not found: {zip_path}")
        sys.exit(1)

    export_filename = os.path.basename(zip_path)
    tmp_dir = tempfile.mkdtemp(prefix="rc_export_")

    print(f"Extracting {export_filename}...")
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(tmp_dir)

    # Check if content is nested inside a single subfolder
    items = os.listdir(tmp_dir)
    if len(items) == 1 and os.path.isdir(os.path.join(tmp_dir, items[0])):
        extract_dir = os.path.join(tmp_dir, items[0])
    else:
        extract_dir = tmp_dir

    data = load_all_export_data(extract_dir)
    return data, tmp_dir


def deduplicate_records(records: list[dict]) -> list[dict]:
    """Deduplicate a list of records by their 'id' field, keeping the latest version."""
    seen = {}
    for r in records:
        rid = r.get("id")
        if rid is None:
            seen[id(r)] = r  # no ID, keep as-is
            continue
        existing = seen.get(rid)
        if existing is None:
            seen[rid] = r
        else:
            # Keep whichever has the later lastModifiedTime
            new_time = r.get("lastModifiedTime", "")
            old_time = existing.get("lastModifiedTime", "")
            if new_time > old_time:
                seen[rid] = r
    return list(seen.values())


def merge_data(datasets: list[dict]) -> dict:
    """Merge multiple export data dicts into one, deduplicating by record ID."""
    merged = {
        "request_info": {},
        "chats": [],
        "members": [],
        "guests": [],
        "posts": [],
        "events": [],
        "tasks": [],
        "notes": [],
        "files": [],
    }

    # Track the widest time range across all exports
    all_time_from = []
    all_time_to = []

    for data in datasets:
        ri = data.get("request_info", {})
        # Handle both flat and nested "specific" field
        tf = ri.get("timeFrom") or ri.get("specific", {}).get("timeFrom", "")
        tt = ri.get("timeTo") or ri.get("specific", {}).get("timeTo", "")
        if tf:
            all_time_from.append(tf)
        if tt:
            all_time_to.append(tt)

        for key in ["chats", "members", "guests", "posts", "events", "tasks", "notes", "files"]:
            merged[key].extend(data.get(key, []))

    # Deduplicate each record type
    for key in ["chats", "members", "guests", "posts", "events", "tasks", "notes", "files"]:
        before = len(merged[key])
        merged[key] = deduplicate_records(merged[key])
        after = len(merged[key])
        if before != after:
            print(f"  Deduplication: {key} {before} -> {after} records ({before - after} duplicates removed)")

    # Build a merged request_info spanning the full date range
    merged["request_info"] = {
        "timeFrom": min(all_time_from) if all_time_from else "",
        "timeTo": max(all_time_to) if all_time_to else "",
        "contacts": [],
        "chatIds": [],
    }

    return merged


def filter_and_report(data: dict, subject_id: str, output_dir: str, chat_id: str,
                      export_label: str, with_id: str = None, direct_only: bool = False):
    """Apply subject/chat filtering to loaded data and generate a PDF report."""
    person_lookup = build_person_lookup(data["members"], data["guests"])
    chat_lookup = build_chat_lookup(data["chats"])

    # Validate subject exists
    subject_info = person_lookup.get(subject_id)
    if not subject_info:
        print(f"\nWARNING: Subject ID '{subject_id}' was NOT found in the members/guests data.")
        print("  The report will still be generated, but the subject name will show as 'Unknown'.")
        print("  Available member IDs (first 20):")
        for i, (uid, info) in enumerate(list(person_lookup.items())[:20]):
            print(f"    {uid} -> {info['name']} ({info['email']})")
        if len(person_lookup) > 20:
            print(f"    ... and {len(person_lookup) - 20} more")
        print()
        subject_info = {"name": "Unknown", "email": "N/A"}

    # Validate correspondent exists (if --with provided)
    with_info = None
    if with_id:
        with_info = person_lookup.get(with_id)
        if not with_info:
            print(f"\nWARNING: Correspondent ID '{with_id}' was NOT found in the members/guests data.")
            print("  The report will still be generated, but the correspondent name will show as 'Unknown'.")
            with_info = {"name": "Unknown", "email": "N/A"}

    print(f"\nSubject: {subject_info['name']} (ID: {subject_id})")
    if with_id:
        print(f"Correspondent: {with_info['name']} (ID: {with_id})")

    # Filter data to subject
    subject_chats = find_subject_chats(data["chats"], subject_id)
    subject_chat_ids = {c["id"] for c in subject_chats}
    print(f"  Found {len(subject_chats)} chats involving the subject")

    # If --with is specified, narrow to chats where BOTH people are members
    if with_id:
        correspondent_chats = find_subject_chats(data["chats"], with_id)
        correspondent_chat_ids = {c["id"] for c in correspondent_chats}
        shared_chat_ids = subject_chat_ids & correspondent_chat_ids
        subject_chats = [c for c in subject_chats if c["id"] in shared_chat_ids]
        subject_chat_ids = shared_chat_ids
        print(f"  Narrowed to {len(subject_chats)} shared chats between subject and correspondent")

    # If --direct-only, further filter to Direct type chats
    if direct_only:
        subject_chats = [
            c for c in subject_chats
            if c.get("Type", c.get("type", "")) == "Direct"
        ]
        subject_chat_ids = {c["id"] for c in subject_chats}
        print(f"  Filtered to {len(subject_chats)} Direct (1-on-1) chats only")

    # If a specific chat ID was provided, narrow scope to just that chat
    if chat_id:
        if chat_id not in chat_lookup:
            print(f"\nERROR: Chat ID '{chat_id}' was NOT found in the export data.")
            print("  Available chat IDs:")
            for cid, chat in chat_lookup.items():
                chat_name = get_chat_display_name(chat, person_lookup)
                print(f"    {cid} -> {chat_name}")
            sys.exit(1)

        if chat_id not in subject_chat_ids:
            print(f"\nWARNING: Subject '{subject_id}' is NOT a member of chat '{chat_id}'.")
            print("  The report will still be generated, but the subject may not appear in messages.")

        target_chat = chat_lookup[chat_id]
        subject_chats = [target_chat]
        subject_chat_ids = {chat_id}
        print(f"  Narrowed to specific chat: {get_chat_display_name(target_chat, person_lookup)}")

    filtered_posts = filter_posts_by_chats(data["posts"], subject_chat_ids)

    # If --with is specified, in non-Direct chats only keep messages from either person
    if with_id:
        target_senders = {subject_id, with_id}
        narrowed_posts = []
        for p in filtered_posts:
            chat = chat_lookup.get(p.get("chatId", ""), {})
            chat_type = chat.get("Type", chat.get("type", ""))
            creator_id = p.get("creator", {}).get("id", "")
            # In Direct chats, all messages are between the two people anyway
            # In group/team chats, only keep messages from either person
            if chat_type == "Direct" or creator_id in target_senders:
                narrowed_posts.append(p)
        before_count = len(filtered_posts)
        filtered_posts = narrowed_posts
        if before_count != len(filtered_posts):
            print(f"  Filtered messages to subject/correspondent only: {before_count} -> {len(filtered_posts)}")

    print(f"  Found {len(filtered_posts)} messages in those chats")

    filtered_tasks = filter_tasks_by_subject(data["tasks"], subject_id, subject_chat_ids)
    filtered_notes = filter_by_chat_ids(data["notes"], subject_chat_ids)
    filtered_events = filter_by_chat_ids(data["events"], subject_chat_ids)
    filtered_files = filter_by_chat_ids(data["files"], subject_chat_ids)
    print(f"  Found {len(filtered_tasks)} tasks, {len(filtered_notes)} notes, "
          f"{len(filtered_events)} events, {len(filtered_files)} files")

    # Generate report filename with timestamp
    timestamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    safe_name = subject_info["name"].replace(" ", "_").replace("/", "_")
    if with_id:
        safe_corr = with_info["name"].replace(" ", "_").replace("/", "_")
        pdf_filename = f"compliance_report_{safe_name}_with_{safe_corr}_{export_label}_{timestamp}.pdf"
    else:
        pdf_filename = f"compliance_report_{safe_name}_{subject_id}_{export_label}_{timestamp}.pdf"
    pdf_path = os.path.join(output_dir, pdf_filename)

    # Generate PDF
    generate_pdf_report(
        output_path=pdf_path,
        subject_id=subject_id,
        subject_info=subject_info,
        request_info=data["request_info"],
        subject_chats=subject_chats,
        filtered_posts=filtered_posts,
        filtered_tasks=filtered_tasks,
        filtered_notes=filtered_notes,
        filtered_events=filtered_events,
        filtered_files=filtered_files,
        person_lookup=person_lookup,
        chat_lookup=chat_lookup,
        export_filename=export_label,
        with_id=with_id,
        with_info=with_info,
    )

    print(f"\n{'='*60}")
    print(f"DONE. Report saved to: {pdf_path}")
    print(f"{'='*60}")
    return pdf_path


def run(zip_paths: list[str], subject_id: str, output_dir: str,
        chat_id: str = None, merge: bool = False, with_id: str = None,
        direct_only: bool = False):
    """Top-level orchestration supporting single, multi-separate, or multi-merged modes."""
    output_dir = os.path.abspath(output_dir)
    os.makedirs(output_dir, exist_ok=True)

    tmp_dirs = []
    try:
        if merge and len(zip_paths) > 1:
            # --- MERGED MODE ---
            print(f"\n{'='*60}")
            print(f"MERGE MODE: Combining {len(zip_paths)} export files")
            print(f"{'='*60}\n")

            datasets = []
            for zp in zip_paths:
                data, tmp_dir = extract_and_load_zip(zp)
                datasets.append(data)
                tmp_dirs.append(tmp_dir)

            print(f"\nMerging {len(datasets)} datasets...")
            merged_data = merge_data(datasets)

            total = {k: len(v) for k, v in merged_data.items() if isinstance(v, list)}
            print(f"  Merged totals: {total}")

            zip_names = [os.path.basename(zp) for zp in zip_paths]
            export_label = "merged_" + "_".join(
                os.path.splitext(n)[0][:15] for n in zip_names[:3]
            )
            if len(zip_names) > 3:
                export_label += f"_+{len(zip_names) - 3}more"

            filter_and_report(merged_data, subject_id, output_dir, chat_id,
                              export_label, with_id, direct_only)

        else:
            # --- SEPARATE MODE (also handles single zip) ---
            for i, zp in enumerate(zip_paths):
                if len(zip_paths) > 1:
                    print(f"\n{'='*60}")
                    print(f"Processing file {i+1} of {len(zip_paths)}: {os.path.basename(zp)}")
                    print(f"{'='*60}\n")

                data, tmp_dir = extract_and_load_zip(zp)
                tmp_dirs.append(tmp_dir)

                export_label = os.path.splitext(os.path.basename(zp))[0]
                filter_and_report(data, subject_id, output_dir, chat_id,
                                  export_label, with_id, direct_only)

    finally:
        for td in tmp_dirs:
            shutil.rmtree(td, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(
        description="Parse RingCentral Compliance Export and generate a filtered PDF report.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  Single export:
    python rc_compliance_parser.py export.zip -s 62288329016

  Single export with chat filter:
    python rc_compliance_parser.py export.zip -s 62288329016 -c chat_abc123

  Multiple exports, separate reports:
    python rc_compliance_parser.py export1.zip export2.zip export3.zip -s 62288329016

  Multiple exports, one merged report:
    python rc_compliance_parser.py export1.zip export2.zip export3.zip -s 62288329016 --merge

  Correspondence between two people (all shared chats):
    python rc_compliance_parser.py export.zip -s 62288329016 --with 73399440027

  Correspondence between two people (Direct messages only):
    python rc_compliance_parser.py export.zip -s 62288329016 --with 73399440027 --direct-only

  Combined options:
    python rc_compliance_parser.py export1.zip export2.zip -s 62288329016 --with 73399440027 --direct-only --merge -o ./reports
        """,
    )
    parser.add_argument(
        "zip_paths",
        nargs="+",
        help="Path(s) to one or more RingCentral compliance export zip files",
    )
    parser.add_argument(
        "--subject", "-s",
        required=True,
        dest="subject_id",
        help="RingCentral user ID of the investigation subject",
    )
    parser.add_argument(
        "--output", "-o",
        default="./compliance_output",
        help="Output directory for the generated report(s) (default: ./compliance_output)",
    )
    parser.add_argument(
        "--chat-id", "-c",
        default=None,
        help="Optional: narrow the report to a specific chat/conversation ID",
    )
    parser.add_argument(
        "--merge", "-m",
        action="store_true",
        default=False,
        help="Merge multiple export zips into a single unified report (deduplicates overlapping records)",
    )
    parser.add_argument(
        "--with", "-w",
        default=None,
        dest="with_id",
        help="Optional: filter to conversations between the subject and this second user ID",
    )
    parser.add_argument(
        "--direct-only",
        action="store_true",
        default=False,
        help="When used with --with, limit to Direct (1-on-1) chats only",
    )

    args = parser.parse_args()

    # Validate: --direct-only requires --with
    if args.direct_only and not args.with_id:
        parser.error("--direct-only requires --with to specify a correspondent")

    run(args.zip_paths, args.subject_id, args.output, args.chat_id, args.merge,
        args.with_id, args.direct_only)


if __name__ == "__main__":
    main()
