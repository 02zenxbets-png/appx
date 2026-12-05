---
name: Sarrthiias PW API Subject ID Bug
description: Content endpoints return empty if you pass subjectId._id — must use the batch-subject entry _id instead.
---

# Rule
When calling `v2/batches/{batchId}/subject/{ID}/contents`, the `{ID}` must be the **batch-subject document _id** (the `_id` field on the object returned by `v1/batches/{batchId}/subjects`), NOT the nested `subjectId._id`.

**Why:** The PW backend uses two different ID namespaces. The batch-subject entry `_id` is the join-table document ID; `subjectId._id` is the master subject catalog ID. The contents/topics endpoints are keyed on the join-table ID.

**How to apply:**
```python
# CORRECT
entry_id = s.get("_id")          # batch-subject entry _id
# WRONG
sid_obj = s.get("subjectId", {})
sub_id = sid_obj.get("_id")     # master catalog ID — returns empty content
```

# Video URL Construction
- `item.url` if not empty
- Else construct: `https://d1d34p8vz63oiq.cloudfront.net/{videoDetails._id}/master.mpd`
- `urlType: "penpencilvdo"` videos use cloudfront MPD format

# Notes/PDF URL Construction
- `v2/batches/{bId}/subject/{entry_id}/contents?contentType=notes` gives schedule items
- Call `v1/batches/{bId}/subject/{entry_id}/schedule/{schedId}/schedule-details` for each
- PDF URL = `homeworkIds[].attachmentIds[].baseUrl + key`
- The list endpoint may omit or partially return attachment URLs; merge its PDFs with schedule-details PDFs, deduplicated by URL. Do not fetch details only when the list yields zero PDFs.

**Why:** A list item can contain some usable attachments while still omitting other class notes attached to the same schedule item.

**How to apply:** For each schedule item with an ID, fetch schedule-details and merge both attachment lists. Preserve valid list URLs and add any additional detail URLs.
