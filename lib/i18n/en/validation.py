"""Validation and archive diagnostic messages (English)."""

MESSAGES = {
    "val_literal": "{text}",
    "val_missing_field": "Missing required field: {field}",
    "val_missing_field_at": "{prefix}: missing required field {field}",
    "val_field_type_string": "Field type error: {field} must be a string",
    "val_field_type_bool": "Field type error: {field} must be a boolean",
    "val_field_type_integer": "Field type error: {field} must be an integer",
    "val_field_type_number": "Field type error: {field} must be a number",
    "val_field_out_of_range": "{field} value {value} is out of range; it must be between {min} and {max}",
    "val_field_must_be_string": "{field} must be a string",
    "val_field_must_be_string_typed": "{field} must be a string, got {actual}",
    "val_field_must_be_array": "{field} must be an array",
    "val_field_must_be_nonempty_array": "{field} must be a non-empty array",
    "val_field_must_be_nonempty_string": "{field} must be a non-empty string",
    "val_field_must_be_object": "{field} must be an object",
    "val_field_invalid": "{field} is invalid: {detail}",
    "val_ledger_source_file_not_relative": "source_file must be a project-relative POSIX path",
    "val_ledger_source_file_escapes": "source_file must not be absolute or contain ..",
    "val_ledger_start_after_end": "start must not be greater than end",
    "val_field_bad_timestamp": "{field} is not a valid ISO8601 timestamp: {value}",
    "val_item_must_be_object": "{prefix}: must be an object",
    "val_item_format_object": "{prefix}: malformed data, expected an object",
    "val_path_empty": "{field}: path must not be empty",
    "val_path_traversal": "{field}: reference path escapes the project: {path}",
    "val_path_outside_dir": "{field}: reference path must live under {dir}/: {path}",
    "val_path_missing": "{field}: referenced file does not exist: {path}",
    "val_path_must_be_relative": "{field} must be a project-relative path: {path}",
    "val_image_extension_unsupported": "{field}: unsupported image extension: {path} (only png/jpg/jpeg/webp are supported)",
    "val_content_mode_invalid": "Invalid content_mode: '{value}', must be one of {allowed}",
    "val_source_kind_invalid": "{prefix}: invalid source_kind '{value}', must be one of {allowed}",
    "val_generation_mode_invalid": "Invalid generation_mode: '{value}', must be one of {allowed}",
    "val_deprecated_clues": (
        "project.json contains the deprecated field clues; wait for automatic migration or restart the service"
    ),
    "val_deprecated_field_removable": "{field} is deprecated (now computed on read) and can be safely removed",
    "val_cannot_load_project_json": "Cannot load project.json: {path}",
    "val_cannot_load_script": "Cannot load script file: {path}",
    "val_unrecognized_entry": "Unrecognized extra file/directory found: {name}",
    "val_novel_must_be_object": "The novel field must be an object",
    "val_ledger_status_type": "{prefix}: ledger_status must be a string, got: {value}",
    "val_source_origin_invalid": "{prefix}: invalid source_origin '{value}', must be one of {allowed}",
    "val_source_range_requires_whole_source": "{prefix}: only an episode cut from the whole source (source_origin whole_source) can have source_range",
    "val_whole_source_file_invalid": "whole_source_files[{index}] must be an object with source_file pointing to a .txt or .md file directly under source/",
    "val_episode_missing_num_at": "{prefix}: missing required field episode (integer)",
    "val_episode_missing_title_at": "{prefix}: missing required field title (string, may be empty)",
    "val_episode_missing_num": "Missing required field: episode (integer)",
    "val_ad_only_field": "{field} is only available for ad/short-film projects (content_mode=ad)",
    "val_ad_missing_target_duration": (
        "Missing required field: target_duration (target total duration in seconds for ad/short-film projects)"
    ),
    "val_ad_target_duration_invalid": "Invalid target_duration: {value}, must be a positive integer number of seconds",
    "val_ad_no_default_duration": (
        "Ad/short-film projects do not carry default_duration "
        "(shot durations are budgeted per shot against target_duration)"
    ),
    "val_ad_no_episode_target_duration": (
        "Ad/short-film projects do not carry episode_target_duration "
        "(overall episode length is budgeted against target_duration)"
    ),
    "val_ad_no_grid_storyboard": "Ad/short-film projects do not support multi-grid storyboards (grid_storyboard)",
    "val_ad_episodes_single": "Ad/short-film projects must always have exactly one episode entry (episode 1)",
    "val_ad_shots_missing": "The ad script is missing the shots array",
    "val_ad_duration_drift": (
        "Script total duration {total}s deviates from target_duration {target}s by {delta:.0%}, "
        "beyond the {threshold:.0%} observation threshold (informational only, saving is not blocked)"
    ),
    "val_asset_format_object": "{asset_type} '{name}' has malformed data, expected an object",
    "val_asset_field_must_be_object": "{asset_type} '{name}'.{field} must be an object",
    "val_asset_field_must_be_string": "{asset_type} '{name}'.{field} must be a string, got {actual}",
    "val_asset_field_bad_timestamp": "{asset_type} '{name}'.{field} is not a valid ISO8601 timestamp: {value}",
    "val_asset_field_must_be_string_list": "{asset_type} '{name}'.{field} must be a list of strings, got {actual}",
    "val_asset_field_item_must_be_string": "{asset_type} '{name}'.{field}[{index}] must be a string, got {actual}",
    "val_asset_name_duplicate": (
        "Duplicate project asset name: {duplicate_type} '{duplicate_name}' conflicts with "
        "{first_type} '{first_name}' after strip + Unicode NFC normalization"
    ),
    "val_refs_unregistered": "{prefix}: {field} references {asset_type} entries missing from project.json: {names}",
    "val_missing_defaults_empty_array": "{prefix}: {field} is missing, defaulting to an empty array",
    "val_id_format": "{prefix}: invalid {field} format '{value}', expected E{{n}}S{{nn}}",
    "val_missing_duration_default": "{prefix}: duration_seconds is missing, defaulting to {default}",
    "val_duration_invalid": "{prefix}: invalid duration_seconds '{value}', must be a positive integer",
    "val_utterance_must_be_object": "{prefix} must be an object",
    "val_utterance_kind_invalid": "{prefix} kind must be dialogue or voiceover",
    "val_utterance_text_invalid": "{prefix} text must be a non-empty string",
    "val_utterance_speaker_type": "{prefix} speaker must be a string or null",
    "val_utterance_dialogue_speaker": "{prefix} dialogue must carry a non-empty speaker",
    "val_utterance_voiceover_speaker": "{prefix} voiceover must not carry a speaker",
    "val_scene_speech_overflow": (
        "{prefix}: estimated speech runs {spoken:.1f}s, exceeding the {duration}s scene duration by more than "
        "{tolerance:.0%} (tolerance ceiling {budget:.1f}s); long dialogue may not fit or may sound rushed "
        "(informational only, saving is not blocked)"
    ),
    "val_shot_duration_missing_zero": "{prefix}: duration_seconds is missing, counted as 0 toward the total",
    "val_shot_duration_out_of_range": (
        "{prefix}: invalid duration_seconds '{value}', reference_video mode requires an integer "
        "between {low} and {high}"
    ),
    "val_shot_missing_voiceover_text": (
        "{prefix}: missing required field voiceover_text (voiceover copy, may be an empty string)"
    ),
    "val_unit_id_missing": "{prefix}: unit_id is missing",
    "val_unit_id_missing_required": "{prefix}: missing required field unit_id",
    "val_unit_id_duplicate": "{prefix}: duplicate unit_id '{value}'",
    "val_video_units_missing": "The reference_video script is missing the video_units array",
    "val_unit_duration_range": "{prefix}: duration_seconds must be an integer between {low} and {high}",
    "val_skeleton_noun_segments": "segments",
    "val_skeleton_noun_scenes": "scenes",
    "val_skeleton_noun_shots": "shots",
    "val_skeleton_noun_video_units": "video units",
    "val_route_reference_video": "reference-to-video (reference_video)",
    "val_route_storyboard": "storyboard-to-video (storyboard)",
    "val_skeleton_mismatch_reference_known": (
        "Script skeleton does not match the project generation mode: the mode is {route}, which requires the "
        "{expected} ({expected_noun}) skeleton, but this script uses {actual} ({actual_noun}). "
        "Call generate_script_plan to re-split this episode, then regenerate the script. "
        "The script can still be viewed, edited and exported."
    ),
    "val_skeleton_mismatch_reference_none": (
        "Script skeleton does not match the project generation mode: the mode is {route}, which requires the "
        "{expected} ({expected_noun}) skeleton, but this script has no skeleton array at all. "
        "Call generate_script_plan to re-split this episode, then regenerate the script. "
        "The script can still be viewed, edited and exported."
    ),
    "val_skeleton_mismatch_storyboard_known": (
        "Script skeleton does not match the project generation mode: the mode is {route}, which requires the "
        "{expected} ({expected_noun}) skeleton, but this script uses {actual} ({actual_noun}). "
        "Re-run episode splitting (script_plan) to re-split this episode, then regenerate the script. "
        "The script can still be viewed, edited and exported."
    ),
    "val_skeleton_mismatch_storyboard_none": (
        "Script skeleton does not match the project generation mode: the mode is {route}, which requires the "
        "{expected} ({expected_noun}) skeleton, but this script has no skeleton array at all. "
        "Re-run episode splitting (script_plan) to re-split this episode, then regenerate the script. "
        "The script can still be viewed, edited and exported."
    ),
    "val_unit_duration_clamped": (
        "unit {unit_id} duration {target}s is outside the sensible {low}-{high}s range; clamped to {clamped}s"
    ),
    "val_unit_duration_slotted": (
        "unit {unit_id} duration {duration}s is not one of the model's duration options ({durations}); "
        "snapped to {slot}s"
    ),
    "arch_source_encoding_unconverted": (
        "Source file encoding could not be detected and was not converted to UTF-8: source/{name} "
        "(episode planning cannot read this file)"
    ),
    "arch_provider_asset_links_not_restored": (
        "The project was imported, but {count} asset library links could not be saved; generation sends these "
        "images as image content. Upload them again or select them from the asset library if needed"
    ),
    "arch_non_standard_entry_excluded": "Non-standard top-level directory/file '{entry}' was excluded from the export",
    "arch_invalid_project_json": "Cannot parse {file}: {path}",
    "arch_version_history_malformed": "{location}: the version history is not in the expected format",
    "arch_version_snapshot_path_unmanaged": "{location}: a version record's snapshot path is outside the version directory of its resource type",
    "arch_script_file_repaired": "{location}: automatically repaired to {path}",
    "arch_missing_script_file_pending": "{location}: script not generated yet: {path}",
    "arch_missing_script_file": "{location}: referenced file does not exist: {path}",
    "arch_invalid_script_json": "Cannot parse script file: {path}",
    "arch_deprecated_source_file_removed": "The novel.source_file field is deprecated and was removed",
    "arch_deprecated_field_removed": "{field} is deprecated (now computed on read) and was removed",
    "arch_deprecated_clue_field_removed": (
        "{items_key}[{index}]: deprecated field {field} was removed (use scenes/props instead)"
    ),
    "arch_missing_field_filled": "{items_key}[{index}]: filled in the missing field {field}",
    "arch_unit_unresolved_mentions": (
        "video_units[{index}]: the body mentions asset names missing from project.json: {names}; "
        "they will not produce reference images"
    ),
    "arch_generated_assets_defaults": "{label}[{index}].generated_assets: filled in default fields {fields}",
    "arch_missing_generated_assets": "{label}[{index}]: filled in the missing field generated_assets",
    "arch_invalid_generated_assets": (
        "{label}[{index}]: generated_assets is malformed ({actual}) and was reset to the default structure"
    ),
    "arch_placeholder_character_added": "Automatically added the missing character definition: {name}",
    "arch_placeholder_asset_added": "Automatically added the missing {asset_type} definition: {name}",
    "arch_canonical_path_normalized": "{location}: normalized to {path}",
    "arch_current_asset_materialized": "{location}: restored the current file {target} from {source}",
    "arch_current_asset_restored_from_version": "{location}: restored the current file {target} from {source}",
    "arch_invalid_conflict_policy": "Invalid conflict policy",
    "arch_conflict_policy_unsupported": "conflict_policy only supports prompt, rename or overwrite; got: {value}",
    "arch_import_validation_failed": "Import package validation failed",
    "arch_artifact_activation_failed": "The imported project's artifact state is inconsistent: {reason}",
    "arch_project_migration_failed": "The project data in the archive cannot be upgraded to the current version: {reason}",
    "arch_project_schema_too_old": (
        "The archive uses project schema v{version}, which is older than the minimum supported "
        "v{min_version} ({min_app_version}). Import and upgrade the project in ArcReel {min_app_version}, "
        "re-export it, and then import it into 1.0.0"
    ),
    "arch_import_confirmation_required": "Upgrading the archive changed some content. Confirm before importing",
    "arch_not_a_zip": "The uploaded file is not a valid ZIP archive",
    "arch_zip_encrypted_entry": "The ZIP contains an encrypted entry and cannot be imported: {name}",
    "arch_zip_absolute_path_entry": "The ZIP contains an absolute-path entry: {name}",
    "arch_zip_traversal_entry": "The ZIP contains a path-traversal entry: {name}",
    "arch_zip_symlink_entry": "The ZIP contains a symlink entry: {name}",
    "arch_zip_unparsable_member": "Cannot parse {label}: {path}",
    "arch_multiple_manifests": (
        "The ZIP contains multiple arcreel-export.json files; the project root cannot be determined"
    ),
    "arch_manifest_missing_project_json": "The official export package is missing project.json",
    "arch_no_project_json": "No project.json found in the ZIP",
    "arch_multiple_project_json": "The ZIP contains multiple project.json files; the project root cannot be determined",
    "arch_extract_path_traversal": "Extraction path escapes the target directory: {path}",
    "arch_conflict_detected": "Project ID conflict detected",
    "arch_project_name_conflict": (
        "Project ID '{name}' already exists. Choose to overwrite the existing project or import under a new name."
    ),
    "val_ce_missing_field": "Missing required field: {field}",
    "val_ce_unknown_field": "Unknown field: {field}",
    "val_ce_removed_field": "Field removed from the format: {field} - {reason}",
    "val_ce_invalid_type": "Wrong type; expected {expected}",
    "val_ce_invalid_enum_value": "Value is not allowed here; allowed: {allowed}",
    "val_ce_invalid_value": "Value does not match the format: {detail}",
    "val_ce_schema_violation": "Does not match the definition format: {detail}",
    "val_ce_schema_minimum_constraint": "Minimum allowed: {limit}",
    "val_ce_schema_maximum_constraint": "Maximum allowed: {limit}",
    "val_ce_schema_format_constraint": "Required format not matched: {constraint}",
    "val_ce_schema_forbidden_constraint": "The value matches a forbidden constraint",
    "val_ce_schema_generic_constraint": "Definition constraint not satisfied ({keyword})",
    "val_ce_removed_reason_request_query": (
        "static and dynamic query parameters belong in the url template, credential query in auth.query"
    ),
    "val_ce_removed_reason_status_codes": (
        "HTTP status handling is a runtime policy: 2xx succeeds, 429 and 5xx retry, everything else fails"
    ),
    "val_ce_removed_reason_polling_policy": "polling interval and timeout are runtime policy, not part of a definition",
    "val_ce_removed_reason_extract_source": "extraction always starts at the response body; HTTP status is not a path",
    "val_ce_removed_reason_extract_usage_keys": "usage now lives under poll.extract.usage",
    "val_ce_removed_reason_mime_types": "asset formats are not allow-listed; the provider rejects what it cannot take",
    "val_ce_removed_reason_comfyui_capabilities": (
        "a ComfyUI endpoint derives its capabilities from the node bindings, so the definition holds no declaration"
    ),
    "val_ce_malformed_placeholder": (
        "{fragment} is not a valid placeholder: only bare variables are supported "
        "(such as prompt or inputs.first_frame) — no filters, indexes or expressions, "
        "and every opening brace must be closed"
    ),
    "val_ce_undeclared_variable": "Placeholder {name} references a variable that is not declared",
    "val_ce_api_key_outside_auth": (
        "api_key may only appear in the auth section: credentials stay out of the body and URL, "
        "and out of definitions you share"
    ),
    "val_ce_auth_without_api_key": (
        "The auth section is not empty but never references api_key: leave it empty for a credential-free API, "
        "otherwise make it write the credential"
    ),
    "val_ce_auth_header_conflict": (
        "{header} collides with auth.headers (case-insensitive): only the auth section may write credential headers"
    ),
    "val_ce_header_name_duplicate": (
        "{header} differs from {first} in the same map only by case: HTTP header names are case-insensitive, "
        "so both would be sent"
    ),
    "val_ce_auth_query_conflict": (
        "The URL already carries the query parameter {param} declared in auth.query: "
        "only the auth section may write credential query parameters"
    ),
    "val_ce_auth_query_reserved": "auth.query entry {param} collides with a parameter the artifact download already carries; the credential is overwritten at download time, so pick another name",
    "val_ce_task_id_out_of_scope": "task_id is only available in the poll and result sections",
    "val_ce_result_id_out_of_scope": "result_id is only available in the result section",
    "val_ce_result_id_without_extract": "result_id is referenced but poll.extract does not declare result_id",
    "val_ce_input_out_of_scope": (
        "Asset {name} may only be referenced from submit: poll and result requests carry no assets"
    ),
    "val_ce_list_input_requires_each": "{name} is a list asset; expand it with $each instead of interpolating it",
    "val_ce_each_in_not_list_input": "$each.in points at {name}, which is not a declared list asset",
    "val_ce_each_shape_invalid": (
        "$each takes either item, to spread array elements, or both key and value, to spread object entries; "
        "the two forms cannot be mixed"
    ),
    "val_ce_each_position_mismatch": (
        "The $each form does not match its position: use item in an array position to spread elements, "
        "and key with value in an object position to spread entries"
    ),
    "val_ce_each_alias_reserved": (
        "{name} is a reserved variable inside the loop body and cannot be used as the $each element alias"
    ),
    "val_ce_when_unknown_input": "$when points at {name}, which is not a declared asset",
    "val_ce_input_not_referenced": (
        "The asset is declared but never referenced from submit: it is never sent, and cannot back a capability"
    ),
    "val_ce_enum_map_variable_not_allowed": "{variable} cannot be mapped; mappable variables: {allowed}",
    "val_ce_default_variable_not_allowed": "{variable} cannot have a default; variables that can: {allowed}",
    "val_ce_default_value_type_invalid": "The default for {variable} must be of type {expected}",
    "val_ce_default_value_not_in_enum_map": "The default {value} for {variable} is not in enum_maps; available values: {allowed}",
    "val_ce_status_map_target_invalid": "Status {target} is outside {allowed}; map expiry semantics to failed",
    "val_ce_capability_declared_without_input": (
        "{capability} is declared but submit references no {source} asset, so the capability would lie"
    ),
    "val_ce_capability_input_without_declaration": (
        "submit references a {source} asset without declaring {capability}, "
        "so the asset is sent while the UI hides the capability"
    ),
    "val_ce_capability_incoherent": "Capability {capability} conflicts with its group; required: {requirement}",
    "val_ce_capability_not_declared": "Declare at least one capability as true in capabilities: {allowed}",
    "val_ce_media_type_field_not_allowed": "{name} is not available to a definition whose media type is {media_type}",
    "val_ce_artifact_extract_missing": "No artifact extraction path; write at least one of: {keys}",
    "val_ce_jsonpath_not_a_string": "An extraction path must be a string: {path_expression}",
    "val_ce_jsonpath_surrounding_whitespace": "An extraction path may not be padded with whitespace: {path_expression}",
    "val_ce_jsonpath_missing_root": "An extraction path must start with $: {path_expression}",
    "val_ce_jsonpath_recursive_descent": (
        "Recursive descent is not allowed in extraction paths (at character {position}): {path_expression}"
    ),
    "val_ce_jsonpath_union": (
        "Union selectors are not allowed in extraction paths (at character {position}): {path_expression}"
    ),
    "val_ce_jsonpath_slice_step": (
        "Slice steps are not allowed in extraction paths (at character {position}): {path_expression}"
    ),
    "val_ce_jsonpath_function_extension": (
        "Function extensions are not allowed in extraction paths (at character {position}): {path_expression}"
    ),
    "val_ce_jsonpath_filter_root_reference": (
        "A filter may not reference the root node (at character {position}): {path_expression}"
    ),
    "val_ce_jsonpath_filter_non_singular": (
        "A filter may only use singular queries (at character {position}): {path_expression}"
    ),
    "val_ce_jsonpath_regex_operator": (
        "The regex match operator is not allowed in extraction paths (at character {position}): {path_expression}"
    ),
    "val_ce_jsonpath_syntax": "Extraction path syntax error (at character {position}): {path_expression}",
    "val_ce_jsonpath_evaluation_failed": "Could not evaluate extraction path: {path_expression}",
    "val_ce_template_render_failed": "Could not render the request template: {detail}",
    "val_ce_auth_literal_credential": (
        "This value appears to contain an actual secret key: reference the credential with the api_key "
        "placeholder instead, or the key will be exposed when the definition is exported or shared"
    ),
    "val_ce_template_url_not_string": "The URL template must render to a string",
    "val_ce_unknown_asset_encoding": "Unknown asset encoding: {encoding}",
    "val_ce_input_encoding_not_allowed": "Input source {source} does not support encoding {encoding} (url is only allowed for image input slots)",
    "val_ce_input_url_required": "Input slot {name} requires an external image URL, but none was provided",
    "val_ce_enum_map_value_missing": "enum_maps.{name} has no entry for '{value}'",
    "val_ce_template_text_variable_null": "Variable {name} is null and cannot be embedded in text",
    "val_ce_each_value_not_list": "$each.in points at {name}, whose runtime value is not a list",
    "val_ce_each_key_duplicate": "Object-form $each produced the key {field}, which another key in the same object already uses, so the request cannot carry every input",
    "val_ce_comfyui_binding_required": (
        "{binding_key} must be bound to a node before this endpoint can be saved: "
        "the prompt decides what is drawn, the output decides which file is taken"
    ),
    "val_ce_comfyui_binding_key_not_allowed": (
        "A {media_type} endpoint has no {binding_key} binding; available keys: {allowed}"
    ),
    "val_ce_comfyui_node_not_found": (
        "The workflow has no node {node}: node ids change whenever the workflow is edited, "
        "so re-import it and confirm the node bindings"
    ),
    "val_ce_comfyui_input_not_found": "Node {node} has no input named {input}",
    "val_ce_comfyui_input_is_link": (
        "Input {input} of node {node} is wired from an upstream node and would be overwritten at run time; "
        "bind a literal field instead"
    ),
    "val_ce_comfyui_target_collision": (
        "Input {input} of node {node} is already where {owner} is written, so {binding_key} cannot write the "
        "same field: whichever is filled last overwrites the other"
    ),
    "val_ce_comfyui_class_type_mismatch": (
        "The entry records node {node} as a {class_type}, but the workflow now has it as {actual}: rematching "
        "identifies nodes by type, so a mismatch moves the binding elsewhere. Re-import and confirm the bindings"
    ),
    "val_ce_comfyui_consumer_not_fed": (
        "The flow from reference image node {node} never reaches input {input} of node {consumer}: with the wrong "
        "consumer recorded, a request with fewer images would rewire an unrelated input"
    ),
    "val_ce_comfyui_fps_conflict": (
        "The frame rate has several conflicting sources ({values}): converting a duration into a frame count needs "
        "exactly one frame rate, so keep only one of them"
    ),
    "val_ce_comfyui_ui_format_workflow": (
        "This is a ComfyUI UI-format workflow and cannot be submitted; export it with Export (API) in ComfyUI instead"
    ),
    "val_ce_infer_manual_binding": "A saved node binding; the target the user already confirmed is kept",
    "val_ce_infer_title_marker": "The node title carries an ARCREEL: marker",
    "val_ce_infer_external_node_family": "A {family} parameter node declaring the parameter {parameter}",
    "val_ce_infer_sampler_port_trace": "Traced back from the {port} conditioning port of node {node}",
    "val_ce_infer_alias_with_class_type": "{class_type} commonly carries this semantic",
    "val_ce_infer_alias_only": "The input name {input} is a common name for this semantic",
    "val_ce_infer_link_trace": "Its output feeds input {input} of node {consumer}",
    "val_ce_infer_class_type_tier": "{class_type} is the more reliable carrier among the candidates",
    "val_ce_infer_output_chain": "It sits on the chain that produces the final output",
    "val_ce_infer_title_polarity": "The node title \u201c{title}\u201d points at this polarity",
    "val_ce_infer_note_reference_consumer_unknown": (
        "Reference images feed input {input} of node {node} ({class_type}); that input cannot be rewired when "
        "fewer images are supplied, so the last image is repeated to fill the remaining slots"
    ),
    "val_ce_infer_note_batch_size_above_one": (
        "Input {input} of node {node} ({class_type}) is {value}, so one submission yields several images; "
        "ArcReel does not change this value"
    ),
    "val_ce_infer_note_manual_only_node": (
        "Node {node} is a {class_type}; the {binding_keys} it carries cannot be inferred, so bind them by hand"
    ),
    "val_ce_infer_note_computed_source": (
        "The {binding_key} candidate lands on input {input} of node {node}, but its value is computed upstream "
        "and cannot be written; specify it by hand"
    ),
    "val_ce_infer_note_rematched": "The {binding_key} entries were rematched to node {nodes}",
    "val_ce_infer_note_binding_lost": (
        "The {binding_key} entries have no target in the new workflow (previously node {nodes}); "
        "inference was re-run, please confirm"
    ),
    "val_ce_infer_note_target_taken": (
        "The {binding_key} candidate lands on input {input} of node {node}, which {others} also writes to; "
        "one field can carry only one binding, so it was dropped from the {binding_key} candidates"
    ),
    "val_ce_poll_without_task_id": "The polling request never references task_id; confirm that this is intended",
    "val_ce_jsonpath_wildcard_order": (
        "{path_expression} uses a wildcard: an object wildcard takes the first member only, "
        "and key order may differ between the preview and the backend"
    ),
    "val_market_index_unreadable": "Cannot read the index file: {detail}",
    "val_market_unsupported_schema_version": "Index schema_version {version} is newer than the supported {supported}",
    "val_market_missing_field": "Missing required field: {field}",
    "val_market_invalid_type": "Wrong type; expected {expected}",
    "val_market_invalid_value": "Value violates constraint {keyword}: {constraint}",
    "val_market_slug_invalid": (
        'Invalid slug "{value}": use lowercase letters, digits and hyphens, '
        "start with a letter or digit, at most 64 characters"
    ),
    "val_market_slug_duplicate": 'Slug "{slug}" is used more than once in this market source',
    "val_market_slug_directory_mismatch": 'Slug "{slug}" does not match the definition directory "{directory}"',
    "val_market_path_not_relative": (
        '"{value}" must be a relative path inside the market source: '
        "no leading / or scheme, no .., and it must not point outside the source"
    ),
    "val_market_file_missing": "Referenced file does not exist: {value}",
    "val_market_symlink_not_allowed": (
        '"{value}" is a symbolic link: clients fetching via GitHub raw receive the link target path text, '
        "so use a regular file or directory instead"
    ),
    "val_market_icon_format_invalid": "The icon must be a readable PNG, WebP or SVG whose extension matches its content",
    "val_market_icon_too_large": "The icon is {size} bytes, over the {limit}-byte limit",
    "val_market_icon_not_square": "The icon must be square; it is {width}×{height}",
    "val_market_icon_ambiguous": "An entry directory may contain only one icon file; found: {icons}",
    "val_market_definition_unreadable": "Cannot read the definition: {detail}",
    "val_market_definition_invalid": "The definition failed validation ({code}): {detail}",
    "val_market_projection_mismatch": (
        'Index field {field} is "{index_value}", which differs from "{definition_value}" in the definition meta'
    ),
    "val_market_min_app_version_invalid": 'min_app_version "{value}" is not semver (x.y.z)',
    "val_market_detail_meta_not_object": "The definition has no meta object",
    "val_market_cli_check_passed": "Market source check passed: {directory}",
    "val_market_cli_check_failed": "Market source check failed with {count} issue(s)",
    "val_market_cli_generate_written": "Wrote {path} ({count} entries)",
    "val_market_cli_generate_failed": "Cannot generate the index: {count} issue(s)",
    "draft_violation_source_text_empty": "{label}: source_text is empty. Copy the original passage used by this video unit.",
    "draft_violation_empty_script_plan": "The script plan is empty. Add at least one entry before confirming.",
    "draft_violation_episode_source_unavailable": "The episode source {path} is unreadable or empty. Restore the episode source before confirming.",
    "draft_violation_source_text_not_verbatim": "{label}: source_text is not a verbatim passage: {excerpt}. Copy the original without rewriting or translating.",
    "draft_violation_fullwidth_braces": "{label}: full-width braces in {excerpt}. Use ASCII braces for dialogue and voiceover.",
    "draft_violation_malformed_mention": "{label}: malformed asset reference {excerpt}. Use `@[asset name]` with a nonempty name and paired brackets.",
    "draft_violation_dialogue_line_syntax": "{label}: invalid dialogue syntax in {excerpt}. Use a nonempty speaker reference followed by dialogue in ASCII braces; otherwise it becomes a visual description.",
    "draft_violation_unclosed_brace": "{label}: unclosed brace in {excerpt}. Close each ASCII brace pair.",
    "draft_violation_braces_in_description": "{label}: braces in visual description {excerpt}. Braces are reserved for dialogue and voiceover and must not be nested.",
    "draft_violation_empty_text": "{label}: text is empty. Add a visual description and any required dialogue.",
    "draft_violation_blank_description": "{label}: visual description is missing. Dialogue and voiceover alone cannot produce a visual scene.",
    "draft_violation_unregistered_asset": "{label}: {field} references unregistered assets: {names}. Use registered names or add decisions in new_assets.",
    "draft_violation_unregistered_speaker": "{label}: speakers are not registered characters: {names}. Speakers select reference audio and must be registered characters.",
    "draft_violation_unregistered_speaker_derivative": "{label}: unregistered speaker derivatives: {names}. Register the derivative or use the base character name.",
    "draft_violation_refs_over_limit": "{label}: {count} reference images exceed the limit of {limit}. Describe secondary characters in the background without `@` references.",
    "draft_violation_speakers_over_limit": "{label}: {count} speakers exceed the model reference-audio limit of {limit}. Split shots by speaker so each video unit stays within the limit.",
    "draft_violation_dialogue_overload": "{label}: dialogue needs about {spoken}s, exceeding {duration}s ({tolerance} tolerance, maximum {budget}s). Choose a longer tier, split the unit, or shorten dialogue.",
    "draft_violation_dialogue_line_count_changed": "{label}: dialogue count changed from {before} to {after}. Prompt authoring must preserve dialogue verbatim.",
    "draft_violation_dialogue_rewritten": "{label}: dialogue {index} was rewritten ({before} → {after}). Prompt authoring must preserve dialogue verbatim.",
    "draft_violation_duration_off_tier": "{label}: duration {duration}s is outside supported tiers {tiers}. Choose a supported duration; if a confirmed duration is no longer supported, adjust references or split the script plan again.",
    "draft_violation_invalid_segment_id": "{label}: segment_id must use E{episode}S## and match the episode number.",
    "draft_violation_duplicate_segment_id": "Duplicate segment_id values: {ids}. Each shot ID must be unique within the episode.",
    "draft_violation_duplicate_scene_id": "Duplicate scene_id values: {ids}. Each shot ID must be unique within the episode.",
    "draft_violation_duplicate_unit_id": "Duplicate unit_id values: {ids}. Each video unit ID must be unique within the episode.",
    "draft_violation_blank_novel_text": "{label}: novel_text is blank. Each shot must contain narration copied verbatim from the original.",
    "draft_violation_novel_text_coverage": "Shot novel_text does not cover the original verbatim, completely, and in order. Source: {source}. Copy and join passages in order; if the draft source range is wrong, update it first.",
    "draft_violation_schema_invalid": "Draft {path} does not match the output structure: {detail}. Check required fields, types, and values.",
    "draft_schema_narration_dialogue_forbidden": "narration segments must not contain dialogue; retell character speech in the narration text",
    "draft_schema_dialogue_speaker_required": "dialogue utterances must have a non-empty speaker",
    "draft_schema_voiceover_speaker_forbidden": "voiceover utterances must not have a speaker",
    "draft_schema_empty_video_unit_replan": "empty video units require needs_replan=true and duration_seconds=0",
    "draft_schema_non_empty_video_unit_duration": "non-empty video units require a positive integer duration_seconds",
    "draft_schema_missing": "required field is missing",
    "draft_schema_extra_forbidden": "this field is not supported",
    "draft_schema_literal_error": "must be one of: {expected}",
    "draft_schema_less_than_equal": "must be at most {le}",
    "draft_schema_greater_than_equal": "must be at least {ge}",
    "draft_schema_less_than": "must be less than {lt}",
    "draft_schema_greater_than": "must be greater than {gt}",
    "draft_schema_string_too_short": "minimum length is {min_length}",
    "draft_schema_string_too_long": "maximum length is {max_length}",
    "draft_schema_too_short": "minimum number of items is {min_length}",
    "draft_schema_too_long": "maximum number of items is {max_length}",
    "draft_schema_string_pattern_mismatch": "must match the pattern {pattern}",
    "draft_schema_string_type": "must be a string",
    "draft_schema_int_type": "must be an integer",
    "draft_schema_int_parsing": "must be an integer",
    "draft_schema_int_from_float": "must be an integer",
    "draft_schema_bool_type": "must be a boolean",
    "draft_schema_bool_parsing": "must be a boolean",
    "draft_schema_list_type": "must be an array",
    "draft_schema_model_type": "must be an object",
    "draft_schema_dict_type": "must be an object",
    "draft_schema_non_empty_list": "must be a non-empty array",
    "draft_schema_prompt_authoring_unreadable": "cannot be read as a prompt authoring result",
    "draft_schema_with_value": "{reason} (current value: {value})",
    "draft_schema_choice_separator": ", ",
    "draft_violation_formal_revision_conflict": "Formal content changed during generation. The result is saved as a draft. Merge the latest formal content before promotion.",
    "draft_violation_draft_revision_conflict": "A draft is pending or changed during generation. Promote, discard, or merge the existing draft before retrying.",
    "draft_violation_unit_count_changed": "Prompt authoring produced {actual} video units; expected {expected}. Do not merge, split, add, or remove units at this stage.",
    "draft_violation_formal_revision_missing": "The draft has no formal-script baseline from generation and cannot be promoted safely. Generate a new draft and retry.",
    "draft_violation_new_asset_invalid": "{label}: invalid structure. Check the array, required fields, and decision.",
    "draft_violation_new_asset_name_invalid": "{label}: invalid {field} name: {name}. Use a valid asset name.",
    "draft_violation_new_asset_name_taken": "{label}: name {name} conflicts with {existing} ({asset_type}). Use a different name.",
    "draft_violation_new_asset_derivative_not_character": "{label}: only characters can have derivatives. Use register, merge, or skip.",
    "draft_violation_new_asset_merge_cycle": "{label}: merge cycle: {chain}. Correct target or use register / skip.",
    "draft_violation_new_asset_target_unresolved": "{label}: target {target} is not a registered or newly registered asset of the same type ({asset_type}). Correct target or use register / skip.",
    "draft_violation_new_asset_base_unresolved": "{label}: base {target} is not a registered or newly registered character. Correct target or use register / skip.",
    "draft_violation_mixed_speech": "{label} ({location}): Dialogue and voiceover cannot be mixed. Split the video unit.",
    "draft_violation_needs_replan": "{label} ({location}): The speech combination requires replanning. Split the video unit.",
    "draft_violation_parse_failed": "{label} ({location}): Speech could not be parsed. Correct the input format.",
    "draft_violation_empty_speaker": "{label} ({location}): Dialogue has no speaker. Assign a character.",
}
