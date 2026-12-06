#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck disable=SC1091
source "$SCRIPT_DIR/repo-context.sh"
enter_repo_root "POLL_ERROR" "$@"
shift "$REPO_CONTEXT_SHIFT"

if [[ $# -lt 1 ]]; then
  echo "POLL_ERROR: missing PR_NUMBER. Usage: bash poll.sh [--repo-root <path>] <PR_NUMBER>" >&2
  exit 2
fi

PR="$1"

if ! [[ "$PR" =~ ^[0-9]+$ ]]; then
  echo "POLL_ERROR: PR_NUMBER must be a number, got: $PR" >&2
  exit 2
fi

if ! command -v gh >/dev/null 2>&1; then
  echo "POLL_ERROR: gh CLI not found on PATH" >&2
  exit 3
fi
if ! command -v jq >/dev/null 2>&1; then
  echo "POLL_ERROR: jq not found on PATH" >&2
  exit 3
fi
if ! command -v python3 >/dev/null 2>&1; then
  echo "POLL_ERROR: python3 not found on PATH" >&2
  exit 3
fi

load_enabled_bots "POLL_ERROR" || exit $?
enter_snapshot_dir "POLL_ERROR" || exit $?

# Stage gh output into temp files. Large PRs (dozens of comments) make --argjson
# overflow ARG_MAX; --slurpfile reads from disk and is unbounded. Each gh call paginates,
# so PRs with hundreds of comments work too. WORKDIR is created up-front so every gh
# invocation can route its stderr here — the skill's troubleshooting section promises
# stderr on failure, so silently dropping it via `2>/dev/null` defeats that contract.
# It lives inside SNAP_DIR so staged PR data shares the 0700 protection and the final
# snapshot rename never crosses a filesystem boundary (mv stays atomic).
WORKDIR=$(mktemp -d "$SNAP_DIR/tmp.XXXXXX")
trap 'remove_paths "$WORKDIR"' EXIT

OWNER_REPO=$(gh api 'repos/{owner}/{repo}' --jq .full_name 2>"$WORKDIR/gh_repo_view.err") || {
  echo "POLL_ERROR: REST repository lookup failed (auth? wrong cwd?)" >&2
  cat "$WORKDIR/gh_repo_view.err" >&2
  exit 4
}

SNAPSHOT_FILE=$(snapshot_file_for "$OWNER_REPO" "$PR")

gh api "repos/${OWNER_REPO}/pulls/${PR}" > "$WORKDIR/pr.json" 2>"$WORKDIR/gh_pr.err" || {
  echo "POLL_ERROR: REST PR $PR fetch failed" >&2
  cat "$WORKDIR/gh_pr.err" >&2
  exit 5
}
rest_pages "repos/${OWNER_REPO}/pulls/${PR}/commits" > "$WORKDIR/commits.json" 2>"$WORKDIR/gh_commits.err" || {
  echo "POLL_ERROR: REST commits fetch failed" >&2
  cat "$WORKDIR/gh_commits.err" >&2
  exit 5
}

# user.login here is WITH [bot] suffix.
rest_pages "repos/${OWNER_REPO}/issues/${PR}/comments" > "$WORKDIR/comments.json" 2>"$WORKDIR/gh_issue_comments.err" || {
  echo "POLL_ERROR: REST issue comments fetch failed" >&2
  cat "$WORKDIR/gh_issue_comments.err" >&2
  exit 5
}

printf '[]\n' > "$WORKDIR/reactions.json"
if [[ "$BOT_CODEX" == "true" ]]; then
  rest_pages "repos/${OWNER_REPO}/issues/${PR}/reactions" > "$WORKDIR/reactions.json" 2>"$WORKDIR/gh_reactions.err" || {
    echo "POLL_ERROR: REST reactions fetch failed" >&2
    cat "$WORKDIR/gh_reactions.err" >&2
    exit 5
  }
fi

# Exact reactors on human-authored @codex review comments: comment reaction counts cannot
# identify who added eyes, so an unrelated human reaction would suppress the cold-start fallback.
printf '[]\n' > "$WORKDIR/codex-comment-reactions.json"
if [[ "$BOT_CODEX" == "true" ]]; then
  while IFS= read -r comment_id; do
    rest_pages "repos/${OWNER_REPO}/issues/comments/${comment_id}/reactions" > "$WORKDIR/comment_reactions.json" 2>"$WORKDIR/gh_comment_reactions.err" || {
      echo "POLL_ERROR: REST comment reactions fetch failed for comment ${comment_id}" >&2
      cat "$WORKDIR/gh_comment_reactions.err" >&2
      exit 5
    }
    jq --argjson comment_id "$comment_id" \
      '[.[] | select(.user.login == "chatgpt-codex-connector[bot]") | {comment_id: $comment_id, content}]' \
      "$WORKDIR/comment_reactions.json" > "$WORKDIR/comment_codex_reactions.json"
    jq -s 'add' "$WORKDIR/codex-comment-reactions.json" "$WORKDIR/comment_codex_reactions.json" > "$WORKDIR/codex-comment-reactions.next.json"
    mv "$WORKDIR/codex-comment-reactions.next.json" "$WORKDIR/codex-comment-reactions.json"
  done < <(
    jq -r '.[]
      | select(.user.login != "chatgpt-codex-connector[bot]")
      | select((.body // "") | test("^[ \\t]*@codex review(\\s|$)"; "i"))
      | select((.reactions == null) or ((.reactions.eyes // 0) > 0))
      | .id' "$WORKDIR/comments.json"
  )
fi

rest_pages "repos/${OWNER_REPO}/pulls/${PR}/comments" > "$WORKDIR/inline-comments.json" 2>"$WORKDIR/gh_pr_comments.err" || {
  echo "POLL_ERROR: REST PR review comments fetch failed" >&2
  cat "$WORKDIR/gh_pr_comments.err" >&2
  exit 5
}

rest_pages "repos/${OWNER_REPO}/pulls/${PR}/reviews" > "$WORKDIR/reviews.json" 2>"$WORKDIR/gh_pr_reviews.err" || {
  echo "POLL_ERROR: REST PR reviews fetch failed" >&2
  cat "$WORKDIR/gh_pr_reviews.err" >&2
  exit 5
}

HEAD_SHA=$(jq -r '.head.sha' "$WORKDIR/pr.json")
rest_pages "repos/${OWNER_REPO}/commits/${HEAD_SHA}/check-runs" '[.check_runs[] | {name, app: .app.slug, status, conclusion, started_at}]' > "$WORKDIR/check-runs.json" 2>"$WORKDIR/gh_check_runs.err" || {
  echo "POLL_ERROR: REST check-runs fetch failed" >&2
  cat "$WORKDIR/gh_check_runs.err" >&2
  exit 5
}

SECURITY_ALERTS_AVAILABLE=false
SECURITY_ALERTS_HINT=""
echo '[]' > "$WORKDIR/security-alerts-pr.json"
echo '[]' > "$WORKDIR/security-alerts-base.json"
if [[ "$BOT_CODEQL" == "true" ]]; then
  SECURITY_ALERTS_AVAILABLE=true
  if ! rest_pages "repos/${OWNER_REPO}/code-scanning/alerts?ref=refs/pull/${PR}/merge&state=open" > "$WORKDIR/security-alerts-pr.json" 2>"$WORKDIR/gh_alerts_pr.err"; then
    SECURITY_ALERTS_AVAILABLE=false
    SECURITY_ALERTS_HINT="pr-ref: $(head -n 2 "$WORKDIR/gh_alerts_pr.err" | tr '\n' ' ' | cut -c1-300)"
    echo '[]' > "$WORKDIR/security-alerts-pr.json"
  fi
  if ! rest_pages "repos/${OWNER_REPO}/code-scanning/alerts?state=open" > "$WORKDIR/security-alerts-base.json" 2>"$WORKDIR/gh_alerts_base.err"; then
    SECURITY_ALERTS_AVAILABLE=false
    SECURITY_ALERTS_HINT="${SECURITY_ALERTS_HINT} base: $(head -n 2 "$WORKDIR/gh_alerts_base.err" | tr '\n' ' ' | cut -c1-300)"
    echo '[]' > "$WORKDIR/security-alerts-base.json"
  fi
fi

jq -n --slurpfile pr "$WORKDIR/pr.json" --slurpfile reviews "$WORKDIR/reviews.json" \
  --slurpfile comments "$WORKDIR/comments.json" --slurpfile commits "$WORKDIR/commits.json" '
  {number: $pr[0].number, createdAt: $pr[0].created_at, headRefOid: $pr[0].head.sha,
   reviews: [$reviews[][] | {id: .node_id, author: {login: ((.user.login // "") | sub("\\[bot\\]$"; ""))},
     submittedAt: .submitted_at, state, body}],
   comments: [$comments[][] | {id: .node_id, author: {login: ((.user.login // "") | sub("\\[bot\\]$"; ""))},
     createdAt: .created_at, body}],
   commits: [$commits[][] | {oid: .sha, committedDate: .commit.committer.date}]}
  ' > "$WORKDIR/main.json"

GENERATED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)

SEEN_FILE="${SNAPSHOT_FILE%.json}.seen.json"
if [[ -f "$SEEN_FILE" ]] && jq -e -s 'length == 1 and (.[0] | type == "array")' "$SEEN_FILE" >/dev/null 2>&1; then
  cp "$SEEN_FILE" "$WORKDIR/seen.json"
else
  printf 'null' > "$WORKDIR/seen.json"
fi

ROUNDS_FILE="${SNAPSHOT_FILE%.json}.rounds.json"
ROUNDS=0
LAST_MARKED_AT=""
if [[ -f "$ROUNDS_FILE" ]]; then
  ROUNDS=$(jq -e '.rounds | length' "$ROUNDS_FILE") || {
    echo "POLL_ERROR: round ledger unreadable: $ROUNDS_FILE" >&2
    exit 6
  }
  LAST_MARKED_AT=$(jq -r '.rounds | last | .marked_at // ""' "$ROUNDS_FILE")
fi

jq -n -L "$SCRIPT_DIR" \
  --slurpfile main_w "$WORKDIR/main.json" \
  --slurpfile comments_w "$WORKDIR/comments.json" \
  --slurpfile reactions_w "$WORKDIR/reactions.json" \
  --slurpfile codex_comment_reactions_w "$WORKDIR/codex-comment-reactions.json" \
  --slurpfile inline_comments_w "$WORKDIR/inline-comments.json" \
  --slurpfile reviews_w "$WORKDIR/reviews.json" \
  --slurpfile check_runs_w "$WORKDIR/check-runs.json" \
  --slurpfile security_alerts_pr_w "$WORKDIR/security-alerts-pr.json" \
  --slurpfile security_alerts_base_w "$WORKDIR/security-alerts-base.json" \
  --slurpfile seen_w "$WORKDIR/seen.json" \
  --argjson security_available "$SECURITY_ALERTS_AVAILABLE" \
  --arg security_hint "$SECURITY_ALERTS_HINT" \
  --argjson bot_coderabbit "$BOT_CODERABBIT" \
  --argjson bot_codex "$BOT_CODEX" \
  --argjson bot_codeql "$BOT_CODEQL" \
  --arg repo "$OWNER_REPO" \
  --arg generated_at "$GENERATED_AT" \
  --arg last_marked "$LAST_MARKED_AT" \
  '
  include "signals";
  ($main_w[0]) as $main
  | (($comments_w | add) // []) as $comments
  | (($reactions_w | add) // []) as $reactions
  | ($codex_comment_reactions_w[0]) as $codex_comment_reactions
  | (($inline_comments_w | add) // []) as $inline_comments
  | (($reviews_w | add) // []) as $reviews
  | ($reviews | map(select(.node_id != null))
     | map({key: .node_id, value: .commit_id}) | from_entries) as $review_commit_by_id
  | (($main.commits | map(select(.oid == $main.headRefOid)) | first)
     // ($main.commits | last) | .committedDate) as $last_push
  | (if $last_marked > $last_push then $last_marked else $last_push end) as $fresh_since
  | ($seen_w[0]) as $seen_ids
  # Check-suite reruns leave same-name duplicates; keep only the latest run per name so a
  # superseded failure cannot pin codeql_checks / checks_failing red forever.
  | ((($check_runs_w | add) // []) | group_by(.name) | map(max_by(.started_at))) as $check_runs |

  # is_new with the straggler catch: newer than the freshness watermark (last push or last
  # marked batch), or an id no earlier poll has observed. $seen_ids == null keeps timestamps alone.
  def fresh($ts; $id):
    ($ts > $fresh_since)
    or ($seen_ids != null and $id != null
        and (any($seen_ids[]; . == ($id | tostring)) | not));

  def codex_review_row:
    (.body // "") as $rb
    | .id as $review_id
    | (($review_commit_by_id[$review_id] // null)
       // ($rb | codex_reviewed_commit_from_body)) as $reviewed_commit
    | (if $reviewed_commit == null
       then (.submittedAt > $last_push)
       else ($reviewed_commit | commit_matches_current_head($main.headRefOid))
       end) as $reviewed_current_head
    | {id, submittedAt, state, reviewed_commit: $reviewed_commit,
       reviewed_current_head: $reviewed_current_head,
       has_body_finding: ($rb | codex_body_has_finding),
       is_new: fresh(.submittedAt; .id), preview: ($rb | mk_preview), body};

  def codex_comment_row:
    (.body // "") as $cb
    | ($cb | codex_reviewed_commit_from_body) as $reviewed_commit
    | ($cb | codex_summary_commit) as $summary_commit
    | {id, createdAt, is_new: fresh(.createdAt; .id),
       reviewed_commit: $reviewed_commit,
       reviewed_current_head:
         (if $reviewed_commit != null then ($reviewed_commit | commit_matches_current_head($main.headRefOid))
          # The summary names its commit itself (summary_on_current_head); its creation time says nothing.
          elif $summary_commit != null then false
          else (.createdAt > $last_push)
          end),
       has_pass_marker: ($cb | codex_comment_has_pass_marker),
       summary_on_current_head: (($summary_commit | commit_matches_current_head($main.headRefOid)) and ($cb | codex_summary_failed | not)),
       summary_failed_current_head: (($summary_commit | commit_matches_current_head($main.headRefOid)) and ($cb | codex_summary_failed)),
       preview: ($cb | mk_preview), body};

  def inline_by_bot:
    [$inline_comments[]
     | select((.user.login == "coderabbitai[bot]" and $bot_coderabbit)
              or (.user.login == "chatgpt-codex-connector[bot]" and $bot_codex)
              or (.user.login == "github-advanced-security[bot]" and $bot_codeql))]
    | group_by(.user.login)
    | map({
        key:   .[0].user.login,
        value: map({
          id,
          path,
          commit_id,
          created_at,
          is_new:       fresh(.created_at; .id),
          severity_alt: ([(.body // "") | capture("!\\[(?<s>[^\\]]+)\\]")] | .[0].s // null),
          cr_markers:   (.body | cr_markers_of),
          is_ack:       (.body | is_ack_body),
          preview:      (.body | mk_preview),
          body
        })
      })
    | from_entries;

  # ---- snapshot projection ----
  {
    pr:            $main.number,
    pr_created_at: $main.createdAt,
    head:          $main.headRefOid,
    last_push_at:  $last_push,
    repo:          $repo,
    generated_at:  $generated_at,
    enabled_bots:  {coderabbit: $bot_coderabbit, codex: $bot_codex, codeql: $bot_codeql},
    commits:       [$main.commits[] | {oid, committedDate}],

    coderabbit:
      (if $bot_coderabbit then
        {
          walkthrough: cr_walkthrough_from_rest($comments; $main.reviews; $review_commit_by_id; $main.headRefOid; $last_push),
          other_comments:
            ([$main.comments[] | select(.author.login == "coderabbitai")]
             | sort_by(.createdAt) | .[1:]
             | map({id, createdAt, is_new: fresh(.createdAt; .id), preview: (.body | mk_preview), body})),
          reviews:
            [$main.reviews[] | select(.author.login == "coderabbitai")
             | {id, submittedAt, state, has_outside_diff: (.body | has_outside_diff_body),
                is_new: fresh(.submittedAt; .id), preview: (.body | mk_preview), body}]
        }
       else {walkthrough: null, other_comments: [], reviews: []} end),

    codex:
      (if $bot_codex then
        {
          reviews:
            [$main.reviews[] | select(.author.login == "chatgpt-codex-connector")
             | codex_review_row],
          comments:
            [$main.comments[] | select(.author.login == "chatgpt-codex-connector")
             | codex_comment_row],
          reactions:
            [$reactions[] | select(.user.login == "chatgpt-codex-connector[bot]")
             | {content, created_at, is_new: (.created_at > $last_push)}]
        }
       else {reviews: [], comments: [], reactions: []} end),

    inline_comments_by_user: inline_by_bot,

    codeql_checks:
      (if $bot_codeql then
        [$check_runs[]
         | select(.app == "github-advanced-security"
                  or (.name | test("^Analyze \\(|^codeql-required$|^CodeQL$")))
         | . + {is_failing: (.conclusion | is_failing_conclusion)}]
       else [] end),

    checks_failing:
      [$check_runs[]
       | select(.conclusion | is_failing_conclusion)
       | {name, conclusion}],

    security_alerts:
      (if $bot_codeql then
        {
          available: $security_available,
          unavailable_hint: (if $security_available then null else $security_hint end),
          pr_ref: ("refs/pull/" + ($main.number | tostring) + "/merge"),
          open_introduced:
            (($security_alerts_base_w | add | map(.number)) as $base_numbers
             | [($security_alerts_pr_w | add)[]
                | select(.number as $n | $base_numbers | index($n) | not)
                | {number,
                   rule:              .rule.id,
                   severity:          .rule.severity,
                   security_severity: .rule.security_severity_level,
                   tool:              .tool.name,
                   path:              .most_recent_instance.location.path,
                   url:               .html_url}])
        }
       else {available: false, unavailable_hint: null, pr_ref: null, open_introduced: []} end),

    quota_alerts: quota_alerts_from_comments($comments; $bot_coderabbit; $bot_codex),

    own_trigger_comments:
      [$comments[]
       | (.body // "") as $tb
       | select(
           (.user.login != "coderabbitai[bot]"
            and .user.login != "chatgpt-codex-connector[bot]")
           and (($bot_codex and ($tb | test("^[ \\t]*@codex review(\\s|$)"; "i")))
                or ($bot_coderabbit and ($tb | test("^[ \\t]*@coderabbitai (resume|full review|review)(\\s|$)"; "i"))))
         )
       | .id as $comment_id
       | {author: .user.login, createdAt: .created_at,
          command: ($tb | capture("^[ \\t]*(?<c>@codex review|@coderabbitai (resume|full review|review))"; "i") | .c | ascii_downcase),
          has_codex_eyes: (any($codex_comment_reactions[]; .comment_id == $comment_id and .content == "eyes")),
          body: ($tb | gsub("^\\s+|\\s+$"; ""))}]
  }
  ' > "$WORKDIR/snapshot.json"

mv "$WORKDIR/snapshot.json" "$SNAPSHOT_FILE"

jq -L "$SCRIPT_DIR" --arg snapshot_file "$SNAPSHOT_FILE" --argjson rounds "$ROUNDS" '
  include "signals";
  def prune_hist: if .total == 0 then {total} else . end;
  # Rows carrying reviewed_current_head stay listed after retirement — head
  # status must survive a pushback-only mark — so history excludes them too.
  def shown: (.is_new or (.reviewed_current_head // false));
  def review_history:
    [.[] | select(shown | not)]
    | {total: length, last_submitted_at: (map(.submittedAt) | max // null)}
    | prune_hist;
  . as $s
  | {
      pr:             $s.pr,
      pr_created_at:  $s.pr_created_at,
      head:           $s.head,
      last_push_at:   $s.last_push_at,
      rounds:         $rounds,
      triage_hint:    ($s | triage_hint($rounds)),
      snapshot_file:  $snapshot_file,

      coderabbit:
        (if $s.enabled_bots.coderabbit then
          {
            walkthrough: ($s.coderabbit.walkthrough | if . == null then null else del(.body) end),
            reviews:
              [$s.coderabbit.reviews[] | select(.is_new)
               | {id, submittedAt, state, has_outside_diff, is_new, preview}],
            reviews_history: ($s.coderabbit.reviews | review_history),
            comments_new:
              [$s.coderabbit.other_comments[] | select(.is_new) | {id, createdAt, preview}],
            comments_history:
              ([$s.coderabbit.other_comments[] | select(.is_new | not)]
               | {total: length, last_created_at: (map(.createdAt) | max // null)}
               | prune_hist)
          }
         else null end),

      codex:
        (if $s.enabled_bots.codex then
          {
            started_current_head:
              ((any($s.codex.comments[]; .summary_failed_current_head) | not)
               and ((any($s.codex.reactions[]; .is_new))
                    or (any($s.codex.reviews[]; .reviewed_current_head))
                    or (any($s.codex.comments[]; .reviewed_current_head or .summary_on_current_head))
                    or (any($s.own_trigger_comments[];
                            .command == "@codex review" and .has_codex_eyes
                            and .createdAt > $s.last_push_at)))),
            failed_current_head: any($s.codex.comments[]; .summary_failed_current_head),
            reviews:
              [$s.codex.reviews[] | select(shown)
               | {id, submittedAt, state, reviewed_commit, reviewed_current_head,
                  has_body_finding, is_new, preview}],
            reviews_history: ($s.codex.reviews | review_history),
            comments_new:
              [$s.codex.comments[] | select(shown)
               | {id, createdAt, reviewed_commit, reviewed_current_head, has_pass_marker, is_new, preview}],
            comments_history:
              ([$s.codex.comments[] | select(shown | not)]
               | {total: length, last_created_at: (map(.createdAt) | max // null)}
               | prune_hist),
            reactions: [$s.codex.reactions[] | {content, created_at, is_new}]
          }
         else null end),

      inline_new_by_user:
        ($s.inline_comments_by_user
         | map_values([.[] | select(.is_new)
                       | {id, path, created_at, severity_alt, cr_markers, is_ack, preview}
                       | (if .severity_alt == null then del(.severity_alt) else . end)
                       | (if .cr_markers == [] then del(.cr_markers) else . end)])),
      inline_history_by_user:
        ($s.inline_comments_by_user
         | map_values([.[] | select(.is_new | not)]
                      | {total: length,
                         acked: (map(select(.is_ack)) | length),
                         last_created_at: (map(.created_at) | max // null)}
                      | prune_hist)),

      codeql_checks:
        (if $s.enabled_bots.codeql then
          ($s.codeql_checks
           | {total: length,
              all_ok: ((length > 0) and all(.[]; .status == "completed" and (.is_failing | not))),
              pending: [.[] | select(.status != "completed") | {name, app, status}],
              failing: [.[] | select(.is_failing) | {name, app, conclusion}]})
         else null end),

      checks_failing:  $s.checks_failing,
      security_alerts:
        (if $s.enabled_bots.codeql then
          ($s.security_alerts
           | if .available then {available, open_introduced} else del(.pr_ref) end)
         else null end),
      quota_alerts:    $s.quota_alerts,
      own_trigger_comments: [$s.own_trigger_comments[] | {author, createdAt, command, has_codex_eyes}]
    }
  | if .triage_hint == null then del(.triage_hint) else . end
  | if .coderabbit == null then del(.coderabbit) else . end
  | if .codex == null then del(.codex) else . end
  | if .codeql_checks == null then del(.codeql_checks, .security_alerts) else . end
  ' "$SNAPSHOT_FILE" > "$WORKDIR/index.json"

INDEX_FILE="${SNAPSHOT_FILE%.json}.index.json"

NEW_NORM=$(jq -cS . "$WORKDIR/index.json")
PREV_NORM=""
if [[ -f "$INDEX_FILE" ]]; then
  PREV_NORM=$(jq -cS '.index' "$INDEX_FILE" 2>/dev/null) || PREV_NORM=""
fi

if [[ -n "$PREV_NORM" && "$PREV_NORM" == "$NEW_NORM" ]]; then
  jq -c --arg pr "$PR" '
    {no_change: true,
     head: .index.head,
     last_push_at: .index.last_push_at,
     unchanged_since: .printed_at,
     hint: ("index identical to every poll since unchanged_since; run query.sh " + $pr + " index for the full index")}
  ' "$INDEX_FILE"
else
  jq -n --arg printed_at "$GENERATED_AT" --slurpfile idx "$WORKDIR/index.json" \
    '{printed_at: $printed_at, index: $idx[0]}' > "$WORKDIR/index_store.json"
  mv "$WORKDIR/index_store.json" "$INDEX_FILE"
  jq -r '
    def scalarish: (type != "object") and (type != "array");
    def flatarr: type == "array" and all(.[]?; scalarish);
    def leafobj: type == "object" and all(.[]?; scalarish or flatarr);
    def render($ind):
      if scalarish or flatarr then tojson
      elif leafobj then tojson
      elif type == "array" and all(.[]?; leafobj) then
        "[\n" + ([.[] | $ind + "  " + tojson] | join(",\n")) + "\n" + $ind + "]"
      elif type == "array" then
        "[\n" + ([.[] | $ind + "  " + render($ind + "  ")] | join(",\n")) + "\n" + $ind + "]"
      else
        "{\n" + ([to_entries[] | $ind + "  " + (.key | tojson) + ": "
                  + (.value | render($ind + "  "))] | join(",\n")) + "\n" + $ind + "}"
      end;
    render("")
  ' "$WORKDIR/index.json"
fi

# Last step on purpose: a straggler is new solely because its id is unseen, so the id must
# not be acknowledged until the index that surfaces it has been stored and printed —
# a ledger advanced before a failed/interrupted emission would fold the item into history
# unseen. Union with the staged previous ledger: a transiently missing id (partial API
# response) must not resurface as new on a later poll. Reactions carry no stable identity
# and stay out.
jq -c --slurpfile prev "$WORKDIR/seen.json" '
  [.coderabbit.other_comments[]?.id, .coderabbit.reviews[]?.id,
   .codex.reviews[]?.id, .codex.comments[]?.id,
   ((.inline_comments_by_user // {})[]?[]?.id)]
  | map(select(. != null) | tostring)
  | . + ($prev[0] // [])
  | unique
' "$SNAPSHOT_FILE" > "$WORKDIR/seen_next.json"
mv "$WORKDIR/seen_next.json" "$SEEN_FILE"
