[.[] | select(.context | startswith("ci/circleci"))]
| group_by(.context)
| map(sort_by(.id) | last) as $c
| "\($c | length) contexts; success=\([$c[] | select(.state == "success")] | length) pending=\([$c[] | select(.state == "pending")] | length) failure=\([$c[] | select(.state == "failure")] | length)",
  ($c[] | select(.state != "success") | "NOT-GREEN \(.context) \(.state) \(.created_at) \(.target_url)")
