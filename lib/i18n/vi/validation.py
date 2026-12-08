"""Thông báo kiểm tra dữ liệu và chẩn đoán gói lưu trữ (tiếng Việt)."""

MESSAGES = {
    "val_literal": "{text}",
    "val_missing_field": "Thiếu trường bắt buộc: {field}",
    "val_missing_field_at": "{prefix}: thiếu trường bắt buộc {field}",
    "val_field_type_string": "Sai kiểu trường: {field} phải là chuỗi",
    "val_field_type_bool": "Sai kiểu trường: {field} phải là boolean",
    "val_field_type_integer": "Sai kiểu trường: {field} phải là số nguyên",
    "val_field_type_number": "Sai kiểu trường: {field} phải là số",
    "val_field_out_of_range": "Giá trị {value} của {field} nằm ngoài phạm vi; phải từ {min} đến {max}",
    "val_field_must_be_string": "{field} phải là chuỗi",
    "val_field_must_be_string_typed": "{field} phải là chuỗi, hiện là {actual}",
    "val_field_must_be_array": "{field} phải là mảng",
    "val_field_must_be_nonempty_array": "{field} phải là mảng không rỗng",
    "val_field_must_be_nonempty_string": "{field} phải là chuỗi không rỗng",
    "val_field_must_be_object": "{field} phải là đối tượng",
    "val_field_invalid": "{field} không hợp lệ: {detail}",
    "val_ledger_source_file_not_relative": "source_file phải là đường dẫn POSIX tương đối trong dự án",
    "val_ledger_source_file_escapes": "source_file không được là đường dẫn tuyệt đối hoặc chứa ..",
    "val_ledger_start_after_end": "start không được lớn hơn end",
    "val_field_bad_timestamp": "{field} không phải dấu thời gian ISO8601 hợp lệ: {value}",
    "val_item_must_be_object": "{prefix}: phải là đối tượng",
    "val_item_format_object": "{prefix}: dữ liệu sai định dạng, phải là đối tượng",
    "val_path_empty": "{field}: đường dẫn không được để trống",
    "val_path_traversal": "{field}: đường dẫn tham chiếu vượt ra ngoài dự án: {path}",
    "val_path_outside_dir": "{field}: đường dẫn tham chiếu phải nằm trong thư mục {dir}/: {path}",
    "val_path_missing": "{field}: tệp được tham chiếu không tồn tại: {path}",
    "val_path_must_be_relative": "{field} phải là đường dẫn tương đối trong dự án: {path}",
    "val_image_extension_unsupported": "{field}: phần mở rộng ảnh không được hỗ trợ: {path} (chỉ hỗ trợ png/jpg/jpeg/webp)",
    "val_content_mode_invalid": "content_mode không hợp lệ: '{value}', phải thuộc {allowed}",
    "val_source_kind_invalid": "{prefix}: source_kind không hợp lệ: '{value}', phải thuộc {allowed}",
    "val_generation_mode_invalid": "generation_mode không hợp lệ: '{value}', phải thuộc {allowed}",
    "val_deprecated_clues": (
        "project.json chứa trường clues đã ngừng dùng; hãy chờ di trú tự động hoặc khởi động lại dịch vụ"
    ),
    "val_deprecated_field_removable": "{field} đã ngừng dùng (nay được tính khi đọc), có thể xóa an toàn",
    "val_cannot_load_project_json": "Không tải được project.json: {path}",
    "val_cannot_load_script": "Không tải được tệp kịch bản: {path}",
    "val_unrecognized_entry": "Phát hiện tệp/thư mục bổ sung không nhận diện được: {name}",
    "val_novel_must_be_object": "Trường novel phải là đối tượng",
    "val_ledger_status_type": "{prefix}: ledger_status phải là chuỗi, giá trị hiện tại: {value}",
    "val_source_origin_invalid": "{prefix}: source_origin không hợp lệ: '{value}', phải thuộc {allowed}",
    "val_source_range_requires_whole_source": "{prefix}: chỉ tập được cắt từ toàn bộ văn bản nguồn (source_origin là whole_source) mới được có source_range",
    "val_whole_source_file_invalid": "whole_source_files[{index}] phải là đối tượng có source_file trỏ tới tệp .txt hoặc .md nằm trực tiếp trong source/",
    "val_episode_missing_num_at": "{prefix}: thiếu trường bắt buộc episode (số nguyên)",
    "val_episode_missing_title_at": "{prefix}: thiếu trường bắt buộc title (chuỗi, có thể rỗng)",
    "val_episode_missing_num": "Thiếu trường bắt buộc: episode (số nguyên)",
    "val_ad_only_field": "{field} chỉ dùng được cho dự án quảng cáo/phim ngắn (content_mode=ad)",
    "val_ad_missing_target_duration": (
        "Thiếu trường bắt buộc: target_duration (tổng thời lượng mục tiêu tính bằng giây cho dự án quảng cáo/phim ngắn)"
    ),
    "val_ad_target_duration_invalid": "target_duration không hợp lệ: {value}, phải là số giây nguyên dương",
    "val_ad_no_default_duration": (
        "Dự án quảng cáo/phim ngắn không có default_duration "
        "(thời lượng từng cảnh quay được hoạch định theo ngân sách target_duration)"
    ),
    "val_ad_no_episode_target_duration": (
        "Dự án quảng cáo/phim ngắn không có episode_target_duration "
        "(tổng thời lượng mỗi tập được hoạch định theo ngân sách target_duration)"
    ),
    "val_ad_no_grid_storyboard": "Dự án quảng cáo/phim ngắn không hỗ trợ phân cảnh đa lưới (grid_storyboard)",
    "val_ad_episodes_single": "Dự án quảng cáo/phim ngắn phải luôn có đúng một mục tập (tập 1)",
    "val_ad_shots_missing": "Kịch bản ad thiếu mảng shots",
    "val_ad_duration_drift": (
        "Tổng thời lượng kịch bản {total} giây lệch {delta:.0%} so với target_duration {target} giây, "
        "vượt ngưỡng quan sát {threshold:.0%} (chỉ là thông báo, không chặn lưu)"
    ),
    "val_asset_format_object": "{asset_type} '{name}' sai định dạng dữ liệu, phải là đối tượng",
    "val_asset_field_must_be_object": "{asset_type} '{name}'.{field} phải là đối tượng",
    "val_asset_field_must_be_string": "{asset_type} '{name}'.{field} phải là chuỗi, hiện là {actual}",
    "val_asset_field_bad_timestamp": ("{asset_type} '{name}'.{field} không phải dấu thời gian ISO8601 hợp lệ: {value}"),
    "val_asset_field_must_be_string_list": ("{asset_type} '{name}'.{field} phải là danh sách chuỗi, hiện là {actual}"),
    "val_asset_field_item_must_be_string": "{asset_type} '{name}'.{field}[{index}] phải là chuỗi, hiện là {actual}",
    "val_asset_name_duplicate": (
        "Trùng tên tài nguyên dự án: {duplicate_type} '{duplicate_name}' xung đột với "
        "{first_type} '{first_name}' sau khi strip + chuẩn hóa Unicode NFC"
    ),
    "val_refs_unregistered": "{prefix}: {field} tham chiếu {asset_type} không có trong project.json: {names}",
    "val_missing_defaults_empty_array": "{prefix}: thiếu {field}, sẽ dùng mảng rỗng mặc định",
    "val_id_format": "{prefix}: {field} sai định dạng '{value}', phải là E{{n}}S{{nn}}",
    "val_missing_duration_default": "{prefix}: thiếu duration_seconds, sẽ dùng giá trị mặc định {default}",
    "val_duration_invalid": "{prefix}: duration_seconds không hợp lệ '{value}', phải là số nguyên dương",
    "val_utterance_must_be_object": "{prefix} phải là đối tượng",
    "val_utterance_kind_invalid": "{prefix} kind phải là dialogue hoặc voiceover",
    "val_utterance_text_invalid": "{prefix} text phải là chuỗi không rỗng",
    "val_utterance_speaker_type": "{prefix} speaker phải là chuỗi hoặc null",
    "val_utterance_dialogue_speaker": "{prefix} dialogue phải có speaker không rỗng",
    "val_utterance_voiceover_speaker": "{prefix} voiceover không được có speaker",
    "val_scene_speech_overflow": (
        "{prefix}: thời lượng thoại ước tính {spoken:.1f} giây vượt thời lượng cảnh {duration} giây quá "
        "{tolerance:.0%} (trần dung sai {budget:.1f} giây); thoại dài có thể không kịp nói hoặc nghe quá nhanh "
        "(chỉ là thông báo, không chặn lưu)"
    ),
    "val_shot_duration_missing_zero": "{prefix}: thiếu duration_seconds, sẽ tính 0 vào tổng thời lượng",
    "val_shot_duration_out_of_range": (
        "{prefix}: duration_seconds không hợp lệ '{value}', chế độ reference_video yêu cầu số nguyên "
        "trong khoảng {low}-{high}"
    ),
    "val_shot_missing_voiceover_text": (
        "{prefix}: thiếu trường bắt buộc voiceover_text (lời thuyết minh, có thể là chuỗi rỗng)"
    ),
    "val_unit_id_missing": "{prefix}: thiếu unit_id",
    "val_unit_id_missing_required": "{prefix}: thiếu trường bắt buộc unit_id",
    "val_unit_id_duplicate": "{prefix}: unit_id trùng lặp '{value}'",
    "val_video_units_missing": "Kịch bản reference_video thiếu mảng video_units",
    "val_unit_duration_range": "{prefix}: duration_seconds phải là số nguyên trong khoảng {low}-{high}",
    "val_skeleton_noun_segments": "phân cảnh",
    "val_skeleton_noun_scenes": "cảnh",
    "val_skeleton_noun_shots": "cảnh quay",
    "val_skeleton_noun_video_units": "đơn vị video",
    "val_route_reference_video": "sinh video từ ảnh tham chiếu (reference_video)",
    "val_route_storyboard": "sinh video từ storyboard (storyboard)",
    "val_skeleton_mismatch_reference_known": (
        "Khung xương kịch bản không khớp chế độ tạo video của dự án: chế độ là {route}, yêu cầu khung "
        "{expected} ({expected_noun}), nhưng kịch bản hiện dùng {actual} ({actual_noun}). "
        "Hãy gọi generate_script_plan để tách lại tập này rồi sinh lại kịch bản. "
        "Kịch bản vẫn có thể xem, sửa và xuất."
    ),
    "val_skeleton_mismatch_reference_none": (
        "Khung xương kịch bản không khớp chế độ tạo video của dự án: chế độ là {route}, yêu cầu khung "
        "{expected} ({expected_noun}), nhưng kịch bản không có mảng khung xương nào. "
        "Hãy gọi generate_script_plan để tách lại tập này rồi sinh lại kịch bản. "
        "Kịch bản vẫn có thể xem, sửa và xuất."
    ),
    "val_skeleton_mismatch_storyboard_known": (
        "Khung xương kịch bản không khớp chế độ tạo video của dự án: chế độ là {route}, yêu cầu khung "
        "{expected} ({expected_noun}), nhưng kịch bản hiện dùng {actual} ({actual_noun}). "
        "Hãy chạy lại bước tách tập (script_plan) để tách lại tập này rồi sinh lại kịch bản. "
        "Kịch bản vẫn có thể xem, sửa và xuất."
    ),
    "val_skeleton_mismatch_storyboard_none": (
        "Khung xương kịch bản không khớp chế độ tạo video của dự án: chế độ là {route}, yêu cầu khung "
        "{expected} ({expected_noun}), nhưng kịch bản không có mảng khung xương nào. "
        "Hãy chạy lại bước tách tập (script_plan) để tách lại tập này rồi sinh lại kịch bản. "
        "Kịch bản vẫn có thể xem, sửa và xuất."
    ),
    "val_unit_duration_clamped": (
        "unit {unit_id} có thời lượng {target}s nằm ngoài khoảng hợp lý {low}-{high}s; đã cắt về {clamped}s"
    ),
    "val_unit_duration_slotted": (
        "unit {unit_id} có thời lượng {duration}s không thuộc các mức thời lượng của mô hình ({durations}); "
        "đã chọn mức {slot}s"
    ),
    "arch_source_encoding_unconverted": (
        "Không nhận diện được bảng mã tệp nguồn nên chưa chuyển sang UTF-8: source/{name} "
        "(khâu hoạch định tập không đọc được tệp này)"
    ),
    "arch_provider_asset_links_not_restored": (
        "Đã nhập dự án nhưng không lưu được {count} liên kết thư viện tư liệu; khi tạo, các ảnh này được "
        "gửi dưới dạng nội dung ảnh. Nếu cần, hãy tải lên lại hoặc chọn từ thư viện tư liệu"
    ),
    "arch_non_standard_entry_excluded": "Thư mục/tệp cấp cao không chuẩn '{entry}' không được đưa vào bản xuất",
    "arch_invalid_project_json": "Không phân tích được {file}: {path}",
    "arch_version_history_malformed": "{location}: cấu trúc lịch sử phiên bản không đúng định dạng mong đợi",
    "arch_version_snapshot_path_unmanaged": "{location}: đường dẫn ảnh chụp của bản ghi phiên bản nằm ngoài thư mục phiên bản của loại tài nguyên",
    "arch_script_file_repaired": "{location}: đã tự động sửa thành {path}",
    "arch_missing_script_file_pending": "{location}: kịch bản chưa được sinh: {path}",
    "arch_missing_script_file": "{location}: tệp được tham chiếu không tồn tại: {path}",
    "arch_invalid_script_json": "Không phân tích được tệp kịch bản: {path}",
    "arch_deprecated_source_file_removed": "Trường novel.source_file đã ngừng dùng và đã được xóa",
    "arch_deprecated_field_removed": "{field} đã ngừng dùng (nay được tính khi đọc) và đã được xóa",
    "arch_deprecated_clue_field_removed": (
        "{items_key}[{index}]: đã xóa trường ngừng dùng {field} (hãy dùng scenes/props)"
    ),
    "arch_missing_field_filled": "{items_key}[{index}]: đã bổ sung trường còn thiếu {field}",
    "arch_unit_unresolved_mentions": (
        "video_units[{index}]: nội dung tham chiếu tên tài sản không có trong project.json: {names}; "
        "chúng sẽ không tạo ảnh tham chiếu"
    ),
    "arch_generated_assets_defaults": "{label}[{index}].generated_assets: đã bổ sung các trường mặc định {fields}",
    "arch_missing_generated_assets": "{label}[{index}]: đã bổ sung trường còn thiếu generated_assets",
    "arch_invalid_generated_assets": (
        "{label}[{index}]: generated_assets sai hình dạng ({actual}), đã đặt lại về cấu trúc mặc định"
    ),
    "arch_placeholder_character_added": "Đã tự động bổ sung định nghĩa nhân vật còn thiếu: {name}",
    "arch_placeholder_asset_added": "Đã tự động bổ sung định nghĩa {asset_type} còn thiếu: {name}",
    "arch_canonical_path_normalized": "{location}: đã chuẩn hóa thành {path}",
    "arch_current_asset_materialized": "{location}: đã khôi phục tệp hiện hành {target} từ {source}",
    "arch_current_asset_restored_from_version": "{location}: đã khôi phục tệp hiện hành {target} từ {source}",
    "arch_invalid_conflict_policy": "Chính sách xử lý xung đột không hợp lệ",
    "arch_conflict_policy_unsupported": "conflict_policy chỉ hỗ trợ prompt, rename hoặc overwrite; nhận được: {value}",
    "arch_import_validation_failed": "Kiểm tra gói nhập thất bại",
    "arch_artifact_activation_failed": "Trạng thái sản phẩm của dự án nhập không nhất quán: {reason}",
    "arch_project_migration_failed": "Không thể nâng cấp dữ liệu dự án trong gói lên phiên bản hiện tại: {reason}",
    "arch_project_schema_too_old": (
        "Gói nhập dùng cấu trúc dự án v{version}, cũ hơn phiên bản hỗ trợ tối thiểu "
        "v{min_version} ({min_app_version}). Hãy nhập và nâng cấp dự án trong ArcReel {min_app_version}, "
        "xuất lại rồi mới nhập vào 1.0.0"
    ),
    "arch_import_confirmation_required": "Khi nâng cấp gói, một số nội dung đã được điều chỉnh. Hãy xác nhận trước khi nhập",
    "arch_not_a_zip": "Tệp tải lên không phải gói ZIP hợp lệ",
    "arch_zip_encrypted_entry": "ZIP chứa mục đã mã hóa nên không thể nhập: {name}",
    "arch_zip_absolute_path_entry": "ZIP chứa mục có đường dẫn tuyệt đối: {name}",
    "arch_zip_traversal_entry": "ZIP chứa mục vượt cấp thư mục: {name}",
    "arch_zip_symlink_entry": "ZIP chứa mục là liên kết tượng trưng: {name}",
    "arch_zip_unparsable_member": "Không phân tích được {label}: {path}",
    "arch_multiple_manifests": "ZIP chứa nhiều tệp arcreel-export.json nên không xác định được thư mục gốc dự án",
    "arch_manifest_missing_project_json": "Gói xuất chính thức thiếu project.json",
    "arch_no_project_json": "Không tìm thấy project.json trong ZIP",
    "arch_multiple_project_json": "ZIP chứa nhiều tệp project.json nên không xác định được thư mục gốc dự án",
    "arch_extract_path_traversal": "Đường dẫn giải nén vượt ra ngoài thư mục đích: {path}",
    "arch_conflict_detected": "Phát hiện trùng mã dự án",
    "arch_project_name_conflict": (
        "Mã dự án '{name}' đã tồn tại. Hãy chọn ghi đè dự án hiện có hoặc nhập với tên mới."
    ),
    "val_ce_missing_field": "Thiếu trường bắt buộc: {field}",
    "val_ce_unknown_field": "Trường không xác định: {field}",
    "val_ce_removed_field": "Trường đã bị loại khỏi định dạng: {field} - {reason}",
    "val_ce_invalid_type": "Sai kiểu dữ liệu, cần {expected}",
    "val_ce_invalid_enum_value": "Giá trị không được phép, các giá trị hợp lệ: {allowed}",
    "val_ce_invalid_value": "Giá trị không đúng định dạng: {detail}",
    "val_ce_schema_violation": "Không khớp định dạng định nghĩa: {detail}",
    "val_ce_schema_minimum_constraint": "Giá trị hoặc số lượng tối thiểu được phép: {limit}",
    "val_ce_schema_maximum_constraint": "Giá trị hoặc số lượng tối đa được phép: {limit}",
    "val_ce_schema_format_constraint": "Không khớp định dạng bắt buộc: {constraint}",
    "val_ce_schema_forbidden_constraint": "Giá trị thuộc phạm vi bị cấm",
    "val_ce_schema_generic_constraint": "Chưa thỏa mãn ràng buộc định nghĩa ({keyword})",
    "val_ce_removed_reason_request_query": (
        "tham số query tĩnh và động đều viết trong mẫu url, query chứa thông tin xác thực thuộc về auth.query"
    ),
    "val_ce_removed_reason_status_codes": (
        "chính sách mã HTTP thuộc về thời gian chạy: 2xx thành công, 429 và 5xx thử lại, còn lại là thất bại"
    ),
    "val_ce_removed_reason_polling_policy": (
        "chu kỳ và thời gian chờ khi hỏi trạng thái là chính sách thời gian chạy, không nằm trong định nghĩa"
    ),
    "val_ce_removed_reason_extract_source": (
        "việc trích xuất luôn bắt đầu từ thân phản hồi; mã trạng thái HTTP không đi qua JSONPath"
    ),
    "val_ce_removed_reason_extract_usage_keys": "mức sử dụng nay nằm trong poll.extract.usage",
    "val_ce_removed_reason_mime_types": (
        "định dạng tư liệu không có danh sách cho phép; nhà cung cấp sẽ từ chối định dạng không nhận"
    ),
    "val_ce_removed_reason_comfyui_capabilities": (
        "điểm cuối ComfyUI suy ra năng lực từ các liên kết node nên định nghĩa không lưu khai báo năng lực"
    ),
    "val_ce_malformed_placeholder": (
        "{fragment} không phải là chỗ giữ hợp lệ: chỉ hỗ trợ biến trần "
        "(như prompt hoặc inputs.first_frame) — không có bộ lọc, chỉ số hay biểu thức, "
        "và mọi dấu ngoặc mở đều phải được đóng"
    ),
    "val_ce_undeclared_variable": "Chỗ giữ {name} tham chiếu tới một biến chưa được khai báo",
    "val_ce_api_key_outside_auth": (
        "api_key chỉ được xuất hiện trong mục auth: thông tin xác thực không đi vào thân yêu cầu hay URL, "
        "và cũng không nằm trong định nghĩa bạn chia sẻ"
    ),
    "val_ce_auth_without_api_key": (
        "Mục auth không rỗng nhưng không tham chiếu api_key: hãy để trống nếu API không cần thông tin xác thực, "
        "nếu không hãy để mục này ghi thông tin xác thực"
    ),
    "val_ce_auth_header_conflict": (
        "{header} trùng tên với auth.headers (không phân biệt hoa thường): chỉ mục auth mới được ghi header xác thực"
    ),
    "val_ce_header_name_duplicate": (
        "{header} chỉ khác {first} trong cùng một bảng ở chữ hoa chữ thường: tên header HTTP không phân biệt "
        "hoa thường nên cả hai đều được gửi đi"
    ),
    "val_ce_auth_query_conflict": (
        "URL đã mang tham số query {param} trùng với auth.query: chỉ mục auth mới được ghi query xác thực"
    ),
    "val_ce_auth_query_reserved": "Mục {param} trong auth.query trùng tên với tham số mà bước tải sản phẩm đã mang theo; thông tin xác thực sẽ bị ghi đè khi tải, hãy đổi tên khác",
    "val_ce_task_id_out_of_scope": "task_id chỉ dùng được trong mục poll và result",
    "val_ce_result_id_out_of_scope": "result_id chỉ dùng được trong mục result",
    "val_ce_result_id_without_extract": "Đã tham chiếu result_id nhưng poll.extract không khai báo result_id",
    "val_ce_input_out_of_scope": (
        "Tư liệu {name} chỉ được tham chiếu trong mục submit: yêu cầu hỏi trạng thái và lấy kết quả không mang tư liệu"
    ),
    "val_ce_list_input_requires_each": "{name} là tư liệu dạng danh sách, phải khai triển bằng $each thay vì chèn thẳng",
    "val_ce_each_in_not_list_input": "$each.in trỏ tới {name}, không phải tư liệu dạng danh sách đã khai báo",
    "val_ce_each_shape_invalid": (
        "$each hoặc dùng item để trải thành phần tử mảng, hoặc dùng đồng thời key và value để trải thành cặp "
        "khóa – giá trị; không được trộn hai cách viết"
    ),
    "val_ce_each_position_mismatch": (
        "Cách viết $each không khớp với vị trí: ở vị trí mảng dùng item để trải thành phần tử, "
        "ở vị trí đối tượng dùng key cùng value để trải thành cặp khóa – giá trị"
    ),
    "val_ce_each_alias_reserved": (
        "{name} là biến dành riêng bên trong thân vòng lặp, không thể dùng làm bí danh phần tử của $each"
    ),
    "val_ce_when_unknown_input": "$when trỏ tới {name}, không phải tư liệu đã khai báo",
    "val_ce_input_not_referenced": (
        "Tư liệu được khai báo nhưng không được tham chiếu trong submit: nó không bao giờ được gửi đi "
        "và cũng không thể làm cơ sở cho một năng lực"
    ),
    "val_ce_enum_map_variable_not_allowed": "{variable} không hỗ trợ ánh xạ, các biến ánh xạ được: {allowed}",
    "val_ce_default_variable_not_allowed": "{variable} không hỗ trợ giá trị mặc định, các biến khai báo được: {allowed}",
    "val_ce_default_value_type_invalid": "Giá trị mặc định của {variable} phải thuộc kiểu {expected}",
    "val_ce_default_value_not_in_enum_map": "Giá trị mặc định {value} của {variable} không có trong enum_maps, các giá trị dùng được: {allowed}",
    "val_ce_status_map_target_invalid": (
        "Trạng thái {target} nằm ngoài {allowed}; hãy ánh xạ ngữ nghĩa hết hạn về failed"
    ),
    "val_ce_capability_declared_without_input": (
        "Đã khai báo {capability} nhưng submit không tham chiếu tư liệu {source} nào, năng lực sẽ sai sự thật"
    ),
    "val_ce_capability_input_without_declaration": (
        "submit tham chiếu tư liệu {source} nhưng không khai báo {capability}, "
        "tư liệu vẫn được gửi đi trong khi giao diện không mở năng lực đó"
    ),
    "val_ce_capability_incoherent": "Năng lực {capability} mâu thuẫn với nhóm khai báo; yêu cầu: {requirement}",
    "val_ce_capability_not_declared": "Phải khai báo ít nhất một năng lực là true trong capabilities: {allowed}",
    "val_ce_media_type_field_not_allowed": "{name} không dùng được cho định nghĩa có loại phương tiện {media_type}",
    "val_ce_artifact_extract_missing": "Thiếu đường dẫn trích xuất sản phẩm; cần viết ít nhất một trong: {keys}",
    "val_ce_jsonpath_not_a_string": "Đường dẫn trích xuất phải là chuỗi: {path_expression}",
    "val_ce_jsonpath_surrounding_whitespace": (
        "Đường dẫn trích xuất không được có khoảng trắng ở hai đầu: {path_expression}"
    ),
    "val_ce_jsonpath_missing_root": "Đường dẫn trích xuất phải bắt đầu bằng $: {path_expression}",
    "val_ce_jsonpath_recursive_descent": (
        "Đường dẫn trích xuất không cho phép duyệt đệ quy (tại ký tự {position}): {path_expression}"
    ),
    "val_ce_jsonpath_union": (
        "Đường dẫn trích xuất không cho phép bộ chọn hợp (tại ký tự {position}): {path_expression}"
    ),
    "val_ce_jsonpath_slice_step": (
        "Đường dẫn trích xuất không cho phép bước nhảy khi cắt lát (tại ký tự {position}): {path_expression}"
    ),
    "val_ce_jsonpath_function_extension": (
        "Đường dẫn trích xuất không cho phép hàm mở rộng (tại ký tự {position}): {path_expression}"
    ),
    "val_ce_jsonpath_filter_root_reference": (
        "Bộ lọc không được tham chiếu nút gốc (tại ký tự {position}): {path_expression}"
    ),
    "val_ce_jsonpath_filter_non_singular": (
        "Bộ lọc chỉ được dùng truy vấn đơn trị (tại ký tự {position}): {path_expression}"
    ),
    "val_ce_jsonpath_regex_operator": (
        "Đường dẫn trích xuất không cho phép toán tử khớp biểu thức chính quy (tại ký tự {position}): {path_expression}"
    ),
    "val_ce_jsonpath_syntax": "Lỗi cú pháp đường dẫn trích xuất (tại ký tự {position}): {path_expression}",
    "val_ce_jsonpath_evaluation_failed": "Không thể đánh giá đường dẫn trích xuất: {path_expression}",
    "val_ce_template_render_failed": "Không dựng được mẫu yêu cầu: {detail}",
    "val_ce_auth_literal_credential": (
        "Giá trị này có vẻ chứa khóa bí mật thật: hãy tham chiếu thông tin xác thực qua placeholder api_key, "
        "nếu không khóa sẽ bị lộ khi định nghĩa được xuất hoặc chia sẻ"
    ),
    "val_ce_template_url_not_string": "Mẫu URL phải được dựng thành chuỗi",
    "val_ce_unknown_asset_encoding": "Kiểu mã hóa tư liệu không xác định: {encoding}",
    "val_ce_input_encoding_not_allowed": "Nguồn tư liệu {source} không hỗ trợ kiểu mã hóa {encoding} (url chỉ hỗ trợ các khe đầu vào ảnh)",
    "val_ce_input_url_required": "Khe đầu vào {name} yêu cầu URL ảnh bên ngoài nhưng chưa có URL hợp lệ",
    "val_ce_enum_map_value_missing": "enum_maps.{name} không có ánh xạ cho '{value}'",
    "val_ce_template_text_variable_null": "Biến {name} rỗng nên không thể chèn vào văn bản",
    "val_ce_each_value_not_list": "$each.in trỏ tới {name}, có giá trị khi chạy không phải danh sách",
    "val_ce_each_key_duplicate": "$each dạng đối tượng tạo ra khóa {field} trùng với một khóa khác trong cùng đối tượng, nên yêu cầu không thể mang đủ mọi tư liệu",
    "val_ce_comfyui_binding_required": (
        "{binding_key} phải được liên kết với một node trước khi lưu: "
        "câu lệnh quyết định vẽ gì, đầu ra quyết định lấy tệp nào"
    ),
    "val_ce_comfyui_binding_key_not_allowed": (
        "Điểm cuối {media_type} không có ngữ nghĩa {binding_key}; các khóa khả dụng: {allowed}"
    ),
    "val_ce_comfyui_node_not_found": (
        "Workflow không có node {node}: id node thay đổi mỗi khi workflow được chỉnh sửa, "
        "hãy nhập lại và xác nhận các liên kết node"
    ),
    "val_ce_comfyui_input_not_found": "Node {node} không có đầu vào tên {input}",
    "val_ce_comfyui_input_is_link": (
        "Đầu vào {input} của node {node} được nối từ node phía trên nên giá trị điền vào sẽ bị ghi đè khi chạy; "
        "hãy liên kết tới một trường giá trị trực tiếp"
    ),
    "val_ce_comfyui_target_collision": (
        "Đầu vào {input} của node {node} đã là nơi ghi của {owner}, nên {binding_key} không thể ghi vào cùng "
        "một trường: giá trị được điền sau sẽ ghi đè giá trị điền trước"
    ),
    "val_ce_comfyui_class_type_mismatch": (
        "Mục này ghi node {node} là {class_type}, nhưng trong workflow nó hiện là {actual}: việc khớp lại nhận "
        "dạng node theo kiểu, sai lệch sẽ chuyển liên kết sang node khác. Hãy nhập lại và xác nhận các liên kết"
    ),
    "val_ce_comfyui_consumer_not_fed": (
        "Luồng từ node ảnh tham chiếu {node} không hề đến đầu vào {input} của node {consumer}: ghi sai node tiêu "
        "thụ, khi số ảnh giảm đi hệ thống sẽ sửa một đầu vào không liên quan"
    ),
    "val_ce_comfyui_fps_conflict": (
        "Tốc độ khung hình có nhiều nguồn mâu thuẫn ({values}): việc quy đổi thời lượng thành số khung hình chỉ "
        "dùng được một tốc độ, hãy chỉ giữ lại một nguồn"
    ),
    "val_ce_comfyui_ui_format_workflow": (
        "Đây là workflow định dạng UI của ComfyUI và không thể gửi đi; hãy xuất bằng Export (API) trong ComfyUI"
    ),
    "val_ce_infer_manual_binding": "Liên kết node đã lưu; giữ nguyên đích mà người dùng đã xác nhận",
    "val_ce_infer_title_marker": "Tiêu đề node mang dấu ARCREEL:",
    "val_ce_infer_external_node_family": "Node tham số của {family}, khai báo tham số {parameter}",
    "val_ce_infer_sampler_port_trace": "Truy ngược từ cổng điều kiện {port} của node {node}",
    "val_ce_infer_alias_with_class_type": "{class_type} thường mang ngữ nghĩa này",
    "val_ce_infer_alias_only": "Tên đầu vào {input} là cách gọi phổ biến của ngữ nghĩa này",
    "val_ce_infer_link_trace": "Đầu ra của nó nối vào đầu vào {input} của node {consumer}",
    "val_ce_infer_class_type_tier": "{class_type} đáng tin hơn trong các ứng viên cùng loại",
    "val_ce_infer_output_chain": "Nó nằm trên chuỗi tạo ra sản phẩm cuối",
    "val_ce_infer_title_polarity": "Tiêu đề node “{title}” chỉ tới cực này",
    "val_ce_infer_note_reference_consumer_unknown": (
        "Ảnh tham chiếu nối vào đầu vào {input} của node {node} ({class_type}); đầu vào này không sửa được "
        "khi số ảnh giảm, nên ảnh cuối sẽ được lặp lại để lấp đầy"
    ),
    "val_ce_infer_note_batch_size_above_one": (
        "Đầu vào {input} của node {node} ({class_type}) là {value}, mỗi lần gửi sẽ ra nhiều ảnh; "
        "ArcReel không thay đổi giá trị này"
    ),
    "val_ce_infer_note_manual_only_node": (
        "Node {node} là {class_type}; không suy luận được {binding_keys} mà nó mang, hãy liên kết thủ công"
    ),
    "val_ce_infer_note_computed_source": (
        "Ứng viên {binding_key} rơi vào đầu vào {input} của node {node}, nhưng giá trị do node tính toán "
        "phía trên sinh ra và không ghi được; hãy chỉ định thủ công"
    ),
    "val_ce_infer_note_rematched": "Các mục {binding_key} đã được khớp lại sang node {nodes}",
    "val_ce_infer_note_binding_lost": (
        "Các mục {binding_key} không còn đích trong workflow mới (trước đây là node {nodes}); "
        "đã chạy lại suy luận, hãy xác nhận"
    ),
    "val_ce_infer_note_target_taken": (
        "Ứng viên của {binding_key} rơi vào đầu vào {input} của node {node}, mà {others} cũng ghi vào trường "
        "đó; một trường chỉ mang được một ngữ nghĩa, nên nó đã bị loại khỏi danh sách ứng viên của {binding_key}"
    ),
    "val_ce_poll_without_task_id": "Yêu cầu hỏi trạng thái không tham chiếu task_id; hãy xác nhận đây là chủ ý",
    "val_ce_jsonpath_wildcard_order": (
        "{path_expression} dùng ký tự đại diện: với đối tượng chỉ lấy thành viên đầu tiên, "
        "và thứ tự khóa có thể khác nhau giữa bản xem trước và phía máy chủ"
    ),
    "val_market_index_unreadable": "Không đọc được tệp chỉ mục: {detail}",
    "val_market_unsupported_schema_version": "Phiên bản định dạng chỉ mục {version} mới hơn phiên bản được hỗ trợ {supported}",
    "val_market_missing_field": "Thiếu trường bắt buộc: {field}",
    "val_market_invalid_type": "Sai kiểu; cần {expected}",
    "val_market_invalid_value": "Giá trị vi phạm ràng buộc {keyword}: {constraint}",
    "val_market_slug_invalid": (
        'Slug "{value}" không hợp lệ: chỉ dùng chữ thường, chữ số và dấu gạch nối, '
        "bắt đầu bằng chữ hoặc số, tối đa 64 ký tự"
    ),
    "val_market_slug_duplicate": 'Slug "{slug}" bị trùng trong nguồn chợ này',
    "val_market_slug_directory_mismatch": 'Slug "{slug}" không khớp với tên thư mục định nghĩa "{directory}"',
    "val_market_path_not_relative": (
        '"{value}" phải là đường dẫn tương đối trong nguồn chợ: '
        "không bắt đầu bằng / hoặc giao thức, không chứa .., không trỏ ra ngoài nguồn"
    ),
    "val_market_file_missing": "Tệp được tham chiếu không tồn tại: {value}",
    "val_market_symlink_not_allowed": (
        '"{value}" là liên kết tượng trưng: máy khách tải qua GitHub raw chỉ nhận được văn bản đường dẫn đích, '
        "hãy dùng tệp hoặc thư mục thực"
    ),
    "val_market_icon_format_invalid": "Biểu tượng phải là PNG, WebP hoặc SVG đọc được, với phần mở rộng khớp nội dung",
    "val_market_icon_too_large": "Biểu tượng có {size} byte, vượt giới hạn {limit} byte",
    "val_market_icon_not_square": "Biểu tượng phải là hình vuông; hiện là {width}×{height}",
    "val_market_icon_ambiguous": "Mỗi thư mục mục chỉ được có một tệp biểu tượng; tìm thấy: {icons}",
    "val_market_definition_unreadable": "Không đọc được định nghĩa: {detail}",
    "val_market_definition_invalid": "Định nghĩa không qua kiểm tra ({code}): {detail}",
    "val_market_projection_mismatch": (
        'Trường chỉ mục {field} là "{index_value}", khác với "{definition_value}" trong meta của định nghĩa'
    ),
    "val_market_min_app_version_invalid": 'min_app_version "{value}" không phải semver (x.y.z)',
    "val_market_detail_meta_not_object": "Định nghĩa không có đối tượng meta",
    "val_market_cli_check_passed": "Kiểm tra nguồn chợ đạt: {directory}",
    "val_market_cli_check_failed": "Kiểm tra nguồn chợ không đạt: {count} vấn đề",
    "val_market_cli_generate_written": "Đã ghi {path} ({count} mục)",
    "val_market_cli_generate_failed": "Không tạo được chỉ mục: {count} vấn đề",
    "draft_violation_source_text_empty": "{label}: source_text trống. Sao chép đoạn văn gốc cho đơn vị video này.",
    "draft_violation_empty_script_plan": "Kế hoạch kịch bản đang trống. Hãy thêm ít nhất một mục trước khi xác nhận.",
    "draft_violation_episode_source_unavailable": "Không thể đọc nguyên văn tập tại {path}, hoặc tệp đang trống. Hãy khôi phục nguyên văn tập trước khi xác nhận.",
    "draft_violation_source_text_not_verbatim": "{label}: source_text không khớp nguyên văn: {excerpt}. Sao chép nguyên văn, không viết lại hoặc dịch.",
    "draft_violation_fullwidth_braces": "{label}: có dấu ngoặc nhọn toàn chiều rộng trong {excerpt}. Dùng ngoặc nhọn ASCII cho thoại và lời ngoài hình.",
    "draft_violation_malformed_mention": "{label}: tham chiếu tài sản sai định dạng {excerpt}. Dùng `@[tên tài sản]` với tên không trống và đủ cặp ngoặc.",
    "draft_violation_dialogue_line_syntax": "{label}: cú pháp thoại sai trong {excerpt}. Ghi người nói và lời thoại trong ngoặc nhọn ASCII; nếu không, văn bản sẽ thành mô tả hình ảnh.",
    "draft_violation_unclosed_brace": "{label}: ngoặc nhọn chưa đóng trong {excerpt}. Đóng đủ từng cặp ngoặc nhọn ASCII.",
    "draft_violation_braces_in_description": "{label}: mô tả hình ảnh chứa ngoặc nhọn {excerpt}. Ngoặc nhọn chỉ dành cho thoại và lời ngoài hình, không được lồng nhau.",
    "draft_violation_empty_text": "{label}: nội dung trống. Thêm mô tả hình ảnh và lời thoại cần thiết.",
    "draft_violation_blank_description": "{label}: thiếu mô tả hình ảnh. Chỉ có thoại và lời ngoài hình thì không thể tạo cảnh.",
    "draft_violation_unregistered_asset": "{label}: {field} tham chiếu tài sản chưa đăng ký: {names}. Dùng tên đã đăng ký hoặc thêm quyết định trong new_assets.",
    "draft_violation_unregistered_speaker": "{label}: người nói chưa được đăng ký là nhân vật: {names}. Người nói xác định âm thanh tham chiếu và phải là nhân vật đã đăng ký.",
    "draft_violation_unregistered_speaker_derivative": "{label}: biến thể người nói chưa đăng ký: {names}. Đăng ký biến thể hoặc dùng tên nhân vật gốc.",
    "draft_violation_refs_over_limit": "{label}: {count} ảnh tham chiếu vượt giới hạn {limit}. Mô tả nhân vật phụ trong bối cảnh, không dùng tham chiếu `@`.",
    "draft_violation_speakers_over_limit": "{label}: {count} người nói vượt giới hạn âm thanh tham chiếu {limit} của mô hình. Chia cảnh theo người nói để mỗi đơn vị video không vượt giới hạn.",
    "draft_violation_dialogue_overload": "{label}: thoại cần khoảng {spoken} giây, vượt {duration} giây (dung sai {tolerance}, tối đa {budget} giây). Chọn thời lượng dài hơn, chia đơn vị hoặc rút gọn thoại.",
    "draft_violation_dialogue_line_count_changed": "{label}: số lời thoại đổi từ {before} thành {after}. Viết lời nhắc phải giữ nguyên lời thoại.",
    "draft_violation_dialogue_rewritten": "{label}: lời thoại {index} bị viết lại ({before} → {after}). Viết lời nhắc phải giữ nguyên lời thoại.",
    "draft_violation_duration_off_tier": "{label}: thời lượng {duration} giây không thuộc các mức hỗ trợ {tiers}. Chọn mức được hỗ trợ; nếu thời lượng đã xác nhận không còn phù hợp, chỉnh tham chiếu hoặc chia lại kế hoạch kịch bản.",
    "draft_violation_invalid_segment_id": "{label}: segment_id phải có định dạng E{episode}S## và khớp số tập.",
    "draft_violation_duplicate_segment_id": "segment_id trùng lặp: {ids}. ID mỗi cảnh phải là duy nhất trong tập.",
    "draft_violation_duplicate_scene_id": "scene_id trùng lặp: {ids}. ID mỗi cảnh phải là duy nhất trong tập.",
    "draft_violation_duplicate_unit_id": "unit_id trùng lặp: {ids}. ID mỗi đơn vị video phải là duy nhất trong tập.",
    "draft_violation_blank_novel_text": "{label}: novel_text trống. Mỗi cảnh phải có lời dẫn sao chép nguyên văn từ bản gốc.",
    "draft_violation_novel_text_coverage": "novel_text các cảnh không bao phủ nguyên văn đầy đủ và đúng thứ tự. Nguồn: {source}. Sao chép và nối theo thứ tự; nếu phạm vi nguồn của bản nháp sai, hãy cập nhật trước.",
    "draft_violation_schema_invalid": "{path} của bản nháp không đúng cấu trúc đầu ra: {detail}. Kiểm tra trường bắt buộc, kiểu và giá trị.",
    "draft_schema_narration_dialogue_forbidden": "phân đoạn thuyết minh không được chứa lời thoại; thuật lại lời nhân vật trong nội dung thuyết minh",
    "draft_schema_dialogue_speaker_required": "lượt lời dialogue phải có speaker không trống",
    "draft_schema_voiceover_speaker_forbidden": "lượt lời voiceover không được có speaker",
    "draft_schema_empty_video_unit_replan": "đơn vị video trống yêu cầu needs_replan=true và duration_seconds=0",
    "draft_schema_non_empty_video_unit_duration": "đơn vị video không trống yêu cầu duration_seconds là số nguyên dương",
    "draft_schema_missing": "thiếu trường bắt buộc",
    "draft_schema_extra_forbidden": "không hỗ trợ trường này",
    "draft_schema_literal_error": "phải là một trong các giá trị: {expected}",
    "draft_schema_less_than_equal": "không được lớn hơn {le}",
    "draft_schema_greater_than_equal": "không được nhỏ hơn {ge}",
    "draft_schema_less_than": "phải nhỏ hơn {lt}",
    "draft_schema_greater_than": "phải lớn hơn {gt}",
    "draft_schema_string_too_short": "phải có ít nhất {min_length} ký tự",
    "draft_schema_string_too_long": "chỉ được có tối đa {max_length} ký tự",
    "draft_schema_too_short": "phải có ít nhất {min_length} phần tử",
    "draft_schema_too_long": "chỉ được có tối đa {max_length} phần tử",
    "draft_schema_string_pattern_mismatch": "phải khớp mẫu {pattern}",
    "draft_schema_string_type": "phải là chuỗi",
    "draft_schema_int_type": "phải là số nguyên",
    "draft_schema_int_parsing": "phải là số nguyên",
    "draft_schema_int_from_float": "phải là số nguyên",
    "draft_schema_bool_type": "phải là boolean",
    "draft_schema_bool_parsing": "phải là boolean",
    "draft_schema_list_type": "phải là mảng",
    "draft_schema_model_type": "phải là đối tượng",
    "draft_schema_dict_type": "phải là đối tượng",
    "draft_schema_non_empty_list": "phải là mảng không rỗng",
    "draft_schema_prompt_authoring_unreadable": "không đọc được theo cấu trúc kết quả viết lời nhắc",
    "draft_schema_with_value": "{reason} (giá trị hiện tại: {value})",
    "draft_schema_choice_separator": ", ",
    "draft_violation_formal_revision_conflict": "Nội dung chính thức đã đổi khi tạo. Kết quả được lưu thành bản nháp. Hợp nhất nội dung mới nhất trước khi chuyển chính thức.",
    "draft_violation_draft_revision_conflict": "Có bản nháp đang chờ xử lý hoặc đã đổi khi tạo. Chuyển chính thức, bỏ hoặc hợp nhất bản nháp trước khi thử lại.",
    "draft_violation_unit_count_changed": "Viết lời nhắc tạo {actual} đơn vị video, cần {expected}. Không gộp, chia, thêm hoặc xóa đơn vị ở bước này.",
    "draft_violation_formal_revision_missing": "Bản nháp thiếu mốc kịch bản chính thức lúc tạo nên không thể chuyển an toàn. Tạo lại bản nháp và thử lại.",
    "draft_violation_new_asset_invalid": "{label}: cấu trúc sai. Kiểm tra mảng, trường bắt buộc và quyết định.",
    "draft_violation_new_asset_name_invalid": "{label}: tên {field} không hợp lệ: {name}. Dùng tên tài sản hợp lệ.",
    "draft_violation_new_asset_name_taken": "{label}: tên {name} xung đột với {existing} ({asset_type}). Dùng tên khác.",
    "draft_violation_new_asset_derivative_not_character": "{label}: chỉ nhân vật mới có biến thể. Dùng register, merge hoặc skip.",
    "draft_violation_new_asset_merge_cycle": "{label}: vòng lặp gộp: {chain}. Sửa target hoặc dùng register / skip.",
    "draft_violation_new_asset_target_unresolved": "{label}: đích {target} không phải tài sản cùng loại đã đăng ký hoặc mới đăng ký ({asset_type}). Sửa target hoặc dùng register / skip.",
    "draft_violation_new_asset_base_unresolved": "{label}: nhân vật gốc {target} chưa được đăng ký hoặc đăng ký mới trong tập. Sửa target hoặc dùng register / skip.",
    "draft_violation_mixed_speech": "{label} ({location}): Không thể trộn thoại và lời ngoài hình. Chia đơn vị video.",
    "draft_violation_needs_replan": "{label} ({location}): Tổ hợp lời nói cần lập kế hoạch lại. Chia đơn vị video.",
    "draft_violation_parse_failed": "{label} ({location}): Không thể phân tích lời nói. Sửa định dạng đầu vào.",
    "draft_violation_empty_speaker": "{label} ({location}): Thoại thiếu người nói. Chỉ định nhân vật.",
}
