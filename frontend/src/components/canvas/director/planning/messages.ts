import type { SupportedLanguage } from "@/i18n";

const zh = {
  title: "摆位提案",
  free: "免费模板按本镜角色顺序选人。采用时替换整个本地片场，可撤销，不会自动保存。",
  single: "单人提案", dialogue: "双人对话提案", reverse: "越肩反打提案", trio: "三人错位提案",
  inspect: "检查连续性", text: "文本模型提案",
  charge: "将本镜画面描述、角色名、动作、运镜、时长和画幅发送给项目文本模型。可能收费，金额未知；关闭面板不保证停止计费。",
  previous: "同时发送上一镜已应用的静态片场（如有）",
  confirm: "确认调用文本模型", accept: "采用提案",
  stale: "草稿或分镜已更改，结果仅供对比。",
  current: "当前片场", proposed: "候选片场", camera: "机位", objects: "对象", tracks: "轨道",
  compared: "已对照上一镜的应用快照。", local: "仅检查本镜静态构图。",
  clear: "未发现明显问题。", invalid: "模型没有返回可用的片场，请检查分镜或改用免费模板。",
  out_of_frame: "主体可能出画", occluded: "主体可能被遮挡", identity_changed: "请核对角色绑定",
  axis_crossed: "越过对话轴线，可有意保留", direction_changed: "屏幕朝向改变",
};

type Messages = typeof zh;
const messages: Record<SupportedLanguage, Messages> = {
  zh,
  en: {
    title: "Blocking proposals",
    free: "Free presets use the cast in shot order. Accepting replaces the local set. You can undo it; nothing is saved.",
    single: "Propose solo", dialogue: "Propose dialogue", reverse: "Propose reverse shoulder", trio: "Propose staggered trio",
    inspect: "Check continuity", text: "Text model proposal",
    charge: "Sends this shot’s image description, character names, action, camera move, duration and aspect ratio to the project text model. Cost unknown. Closing the panel may not stop charges.",
    previous: "Also send the previous applied static set, if available",
    confirm: "Confirm model request", accept: "Accept proposal",
    stale: "The draft or shot changed. Compare only.",
    current: "Current set", proposed: "Proposed set", camera: "Camera", objects: "Objects", tracks: "Tracks",
    compared: "Compared with the previous applied snapshot.", local: "Static framing check for this shot only.",
    clear: "No obvious issues found.", invalid: "The model returned an unusable set. Review the shot or try a free preset.",
    out_of_frame: "Possibly out of frame", occluded: "Possible occlusion", identity_changed: "Check character binding",
    axis_crossed: "Dialogue axis crossed; keep if intentional", direction_changed: "Screen direction changed",
  },
  ru: {
    title: "Варианты мизансцены",
    free: "Бесплатные шаблоны берут персонажей по порядку в кадре. Выбор заменит всю локальную сцену без сохранения. Действие можно отменить.",
    single: "Вариант: один герой", dialogue: "Вариант: диалог", reverse: "Вариант: обратный план из-за плеча", trio: "Вариант: трое в глубину",
    inspect: "Проверить стыковку", text: "Вариант от текстовой модели",
    charge: "Описание кадра, имена персонажей, действия, движение камеры, длительность и формат будут отправлены текстовой модели проекта. Стоимость неизвестна. Закрытие панели не гарантирует отмену оплаты.",
    previous: "Также отправить статическую сцену из предыдущего кадра, если она применена",
    confirm: "Подтвердить запрос к модели", accept: "Принять вариант",
    stale: "Черновик или кадр изменён. Доступно только сравнение.",
    current: "Текущая сцена", proposed: "Предложенная сцена", camera: "Камера", objects: "Объекты", tracks: "Дорожки",
    compared: "Сравнение с применённой сценой предыдущего кадра.", local: "Проверена только композиция этого кадра.",
    clear: "Явных проблем нет.", invalid: "Модель вернула непригодную сцену. Проверьте кадр или выберите бесплатный шаблон.",
    out_of_frame: "Возможно, вне кадра", occluded: "Возможно перекрытие", identity_changed: "Проверьте привязку персонажа",
    axis_crossed: "Ось диалога пересечена. Можно оставить, если это задумано", direction_changed: "Изменилось направление на экране",
  },
  vi: {
    title: "Đề xuất dàn cảnh",
    free: "Mẫu miễn phí chọn nhân vật theo thứ tự trong cảnh. Khi chấp nhận, toàn bộ trường quay cục bộ sẽ được thay thế. Có thể hoàn tác, không tự lưu.",
    single: "Đề xuất một người", dialogue: "Đề xuất đối thoại", reverse: "Đề xuất góc ngược qua vai", trio: "Đề xuất ba người so le",
    inspect: "Kiểm tra tính liên tục", text: "Đề xuất từ mô hình văn bản",
    charge: "Gửi mô tả hình ảnh, tên nhân vật, hành động, chuyển động máy, thời lượng và tỷ lệ khung hình đến mô hình văn bản của dự án. Có thể mất phí, chưa rõ số tiền. Đóng bảng có thể không dừng tính phí.",
    previous: "Gửi cả trường quay tĩnh đã áp dụng ở cảnh trước, nếu có",
    confirm: "Xác nhận gọi mô hình", accept: "Chấp nhận đề xuất",
    stale: "Bản nháp hoặc cảnh đã thay đổi. Chỉ có thể so sánh.",
    current: "Hiện tại", proposed: "Đề xuất", camera: "Máy quay", objects: "Đối tượng", tracks: "Rãnh",
    compared: "Đã so với bố cục áp dụng cho cảnh trước.", local: "Chỉ kiểm tra bố cục tĩnh của cảnh này.",
    clear: "Không thấy vấn đề rõ ràng.", invalid: "Mô hình trả về trường quay không hợp lệ. Hãy kiểm tra cảnh hoặc dùng mẫu miễn phí.",
    out_of_frame: "Có thể ngoài khung hình", occluded: "Có thể bị che", identity_changed: "Kiểm tra liên kết nhân vật",
    axis_crossed: "Đã vượt trục hội thoại, có thể giữ nếu có chủ ý", direction_changed: "Đổi hướng trên màn hình",
  },
};

export function planningMessages(language: string) {
  const code = language.split("-")[0];
  return messages[code === "en" || code === "ru" || code === "vi" ? code : "zh"];
}
