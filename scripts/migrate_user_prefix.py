#!/usr/bin/env python3
"""Copy a user's S3 data from the legacy local-part prefix to the full-email prefix.

Legacy layout used ``kyopark2014`` for ``kyopark2014@gmail.com``. The storage
segment is now the full lowercased login id. This copies (never deletes):

    {old}/...            -> {new}/...
    images/{old}/...     -> images/{new}/...
    docs/{old}/...       -> docs/{new}/...
    artifacts/{old}/...  -> artifacts/{new}/...

Keys that already exist under the new prefix are skipped (new side wins).
Dry-run by default; pass --apply to copy.

    python3 scripts/migrate_user_prefix.py --bucket B --old kyopark2014 --new kyopark2014@gmail.com
"""
from __future__ import annotations

import argparse
import sys

import boto3

TEMPLATES = ("{seg}/", "images/{seg}/", "docs/{seg}/", "artifacts/{seg}/")


def list_keys(s3, bucket: str, prefix: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for o in page.get("Contents", []):
            out[o["Key"]] = o["Size"]
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--region", default="us-west-2")
    ap.add_argument("--old", required=True, help="legacy segment, e.g. kyopark2014")
    ap.add_argument("--new", required=True, help="full login id, e.g. kyopark2014@gmail.com")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    old, new = a.old.strip(), a.new.strip().lower()
    if not old or not new or "/" in old + new or old == new or "@" in old:
        print("invalid --old/--new", file=sys.stderr)
        return 2
    s3 = boto3.client("s3", region_name=a.region)
    total = copied = skipped = 0
    for t in TEMPLATES:
        src_p, dst_p = t.format(seg=old), t.format(seg=new)
        src, dst = list_keys(s3, a.bucket, src_p), list_keys(s3, a.bucket, dst_p)
        todo = [k for k in src if (dst_p + k[len(src_p):]) not in dst]
        skip = len(src) - len(todo)
        print(f"{src_p:<28} src={len(src):>6} already-in-new={skip:>6} to-copy={len(todo):>6}")
        total += len(src)
        skipped += skip
        if not a.apply:
            continue
        for k in todo:
            dk = dst_p + k[len(src_p):]
            # Copy only if the destination is still absent (races with a live app).
            try:
                s3.copy_object(
                    Bucket=a.bucket,
                    Key=dk,
                    CopySource={"Bucket": a.bucket, "Key": k},
                    MetadataDirective="COPY",
                    IfNoneMatch="*",
                )
                copied += 1
            except s3.exceptions.ClientError as e:
                if e.response["Error"]["Code"] in ("PreconditionFailed", "412"):
                    skipped += 1
                else:
                    raise
    print(f"total={total} skipped={skipped} copied={copied} ({'APPLIED' if a.apply else 'DRY-RUN'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
