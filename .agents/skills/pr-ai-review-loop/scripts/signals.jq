def is_failing_conclusion:
  IN("failure", "timed_out", "cancelled", "action_required", "startup_failure");

def mk_preview($max):
  (. // "")
  | gsub("<!--[\\s\\S]*?-->"; "")
  | gsub("!\\[[^\\]]*\\]\\([^\\)]*\\)"; "")
  | gsub("\\s+"; " ")
  | sub("^ +"; "")
  | .[0:$max];

def mk_preview:
  mk_preview(120);

def is_ack_body:
  (. // "")
  | ((test("<!--\\s*<review_comment_addressed>"))
     or (test("<!--\\s*<review_comment_withdrawn>"))
     or (test("^### Summary")));

def cr_markers_of:
  (. // "")[0:300] as $h
  | [
      ["potential_issue", "_⚠️ Potential issue"],
      ["major",           "_🟠 Major"],
      ["minor",           "_🟡 Minor"],
      ["refactor",        "_🛠️ Refactor suggestion"],
      ["verification",    "_💡 Verification agent"],
      ["nitpick",         "_🧹 Nitpick"],
      ["trivial",         "_🔵 Trivial"],
      ["low_value",       "_💤 Low value"]
    ]
  | map(select(.[1] as $pat | $h | contains($pat)) | .[0]);

def commit_matches_current_head($head):
  . as $sha
  | ($sha != null
     and (($head | startswith($sha))
          or ($sha | startswith($head))));

def codex_body_has_finding:
  (. // "") | test("!\\[P[0-3] Badge\\]"; "i");

def has_outside_diff_body:
  (. // "") | test("Outside diff range comments \\([1-9][0-9]*\\)"; "i");

def cr_rate_limited_body:
  (. // "") | test("<!--\\s*This is an auto-generated comment:\\s*rate limited by coderabbit\\.ai\\s*-->");

def cr_skip_marker_body:
  (. // "") | test("<!--\\s*This is an auto-generated comment:\\s*skip review by coderabbit\\.ai\\s*-->");

def cr_no_reviewable_changes_body:
  cr_skip_marker_body and ((. // "") | test("did not have any reviewable changes"; "i"));

def cr_review_skipped_body:
  cr_skip_marker_body and (cr_no_reviewable_changes_body | not);

def cr_paused_body:
  (. // "") | test("(review[s]?\\s+paused|paused\\s+by\\s+coderabbit|automatic reviews are paused|paused\\s+for\\s+this\\s+PR)"; "i");

def quota_alert_body:
  # Match ONLY explicit quota/rate-limit ERROR phrases, restricted to the body head. Bare
  # keywords like "quota" / "rate limit" produce false positives when a bot reply merely
  # discusses quota as a topic. Real alerts pair a keyword with a verb like "exceeded" /
  # "reached" / "exhausted", or use a fixed phrase like "You have reached your ... limit".
  # The CodeRabbit banner marker is CodeRabbit-authored and unambiguous, so that check is
  # not restricted to the head: a preceding change-stack link banner can push the phrase
  # itself past the 500-char window.
  (. // "") as $qb
  | (($qb | cr_rate_limited_body)
     or ($qb[0:500] | test("you(\\x27ve|\\x{2019}ve|\\s+have)\\s+reached your[^\\n]*?limit"; "i"))
     or ($qb[0:500] | test("(usage|rate|api|daily|monthly)\\s+limit[^\\n]*?(exceeded|reached|hit|reset)"; "i"))
     or ($qb[0:500] | test("quota[^\\n]*?(exceeded|exhausted|reached|reset|limit hit)"; "i"))
     or ($qb[0:500] | test("(http\\s*)?429\\b|too many requests"; "i")));

def quota_alerts_from_comments($comments; $cr_enabled; $codex_enabled):
  [$comments[]
   | select((.user.login == "coderabbitai[bot]" and $cr_enabled)
            or (.user.login == "chatgpt-codex-connector[bot]" and $codex_enabled))
   | (.body // "") as $qb
   | select($qb | quota_alert_body)
   | {user: .user.login, created_at, body_head: ($qb[0:300])}];

def cr_walkthrough_head:
  # The reviewed-head anchor CR writes into the walkthrough body, in preference
  # order: the change_assessment_commit marker, the end sha of the "📥 Commits" range line,
  # the final_review_risk_coverage coveredCommitId. null when the body carries none.
  (. // "") as $b
  | (([$b | capture("<!--\\s*change_assessment_commit:\\s*\"(?<sha>[0-9a-fA-F]{7,40})\"")] | .[0].sha // null)
     // ([$b | capture("between [0-9a-fA-F]{7,40} and (?<sha>[0-9a-fA-F]{7,40})")] | .[0].sha // null)
     // ([$b | capture("\"coveredCommitId\":\\s*\"(?<sha>[0-9a-fA-F]{7,40})\"")] | .[0].sha // null));

def cr_walkthrough_from_rest($comments; $reviews; $review_commit_by_id; $head; $last_push):
  [$comments[] | select(.user.login == "coderabbitai[bot]")]
  | sort_by(.created_at)
  | first
  | if . == null then null else
      (.body // "") as $wb
      | ($wb | cr_rate_limited_body) as $rate_limited
      | ($wb | cr_review_skipped_body) as $skipped
      # Freshness is timestamp-based, but a slow review of an older HEAD rewrites the walkthrough
      # after the next push, faking it. The contradiction check is a commit anchor: walkthrough_head
      # parsed from the body when present, else the REST commit_id of the latest CR review.
      | ([$reviews[] | select(.author.login == "coderabbitai")] | sort_by(.submittedAt)
         | last | if . == null then null else ($review_commit_by_id[.id] // null) end)
        as $latest_review_commit
      # A no-reviewable-changes skip keeps the change_assessment_commit marker of the last real
      # review; only its newest range line names the skipped head, so it is the anchor there.
      | (if ($wb | cr_no_reviewable_changes_body)
         then ([$wb | capture("between [0-9a-fA-F]{7,40} and (?<sha>[0-9a-fA-F]{7,40})")] | .[0].sha // null)
         else ($wb | cr_walkthrough_head) end) as $walkthrough_head
      | {
        id,
        created_at,
        updated_at,
        reviewed_current_head:
          ((.updated_at > $last_push) and ($rate_limited | not) and ($skipped | not)
           and (if $walkthrough_head != null
                then ($walkthrough_head | commit_matches_current_head($head))
                elif $latest_review_commit == null then true
                else ($latest_review_commit | commit_matches_current_head($head)) end)),
        walkthrough_head: $walkthrough_head,
        latest_review_commit: $latest_review_commit,
        is_rate_limited: $rate_limited,
        is_review_skipped: $skipped,
        is_ok:          ($wb | test("No actionable comments were generated in the recent review")),
        is_paused:      ($wb | cr_paused_body),
        is_in_progress: ($wb | test("(review in progress by coderabbit|currently processing new changes)"; "i")),
        actionable_count:
          (if ($wb | test("Actionable comments posted:"))
           then ($wb | capture("Actionable comments posted:\\s*(?<n>[0-9]+)") | .n)
           else null end),
        body
      }
    end;

def codex_comment_has_pass_marker:
  (. // "") | gsub("<!--[\\s\\S]*?-->"; "")
  | test("^\\s*Codex Review:\\s*Didn(\\x27|\\x{2019})t find any major issues\\."; "i");

def codex_summary_body:
  (. // "") | test("<!--\\s*codex-pull-request-review-summary\\s*-->");

def codex_reviewed_commit_from_body:
  (. // "")
  | ([capture("Reviewed commit:[* `]*(?<sha>[0-9a-fA-F]{7,40})"; "i")] | .[0].sha // null);

def codex_summary_commit:
  (. // "")
  | ([capture("\"code_review\":\\{\"commit_sha\":\"(?<sha>[0-9a-fA-F]{7,40})\"")] | .[0].sha // null);

def codex_summary_failed:
  (. // "") | test("\"code_review\":\\{[^}]*\"status\":\"failed\"");

def codex_summary_completed:
  (. // "") | test("\"code_review\":\\{[^}]*\"status\":\"completed\"");

# The decision point `triage_hint` targets: a non-ack inline, any new CodeRabbit review (its
# nitpick and outside-diff findings live in the body), or a Codex body finding.
def has_new_findings:
  any((.inline_comments_by_user // {})[]?[]?; .is_new and (.is_ack | not))
  or any(.coderabbit.reviews[]?; .is_new)
  or any(.codex.reviews[]?; .is_new and .has_body_finding);

def triage_hint($rounds):
  if has_new_findings then
    "先逐条定性再动代码，按 review-adjudication 处置。"
    + (if $rounds >= 3 then "已处置 \($rounds) 批：同一处又出意见时，回到根因重整实现（review-adjudication「多轮审查」的收敛）。" else "" end)
  else null end;
