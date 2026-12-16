const en = {
  title: "Previs", video: "Export MP4", glb: "Scene GLB", camera: "Camera JSON",
  cancel: "Cancel export", cancelled: "Export cancelled", encoding: "Encoding…",
  limit: "Shorten the timeline to 30 seconds or less.",
  failed: "Export failed. Check the viewport and try again.",
  quota: "Frame sequence too large (128 MB max). Shorten the timeline.",
  latest: "Last preview", download: "Download again", busy: "The encoder is busy. Try again later.",
  lens: "Use camera JSON for animated field of view and time markers.",
};

const translations: Record<string, typeof en> = {
  en,
  zh: {
    title: "预演", video: "导出预演 MP4", glb: "片场 GLB", camera: "相机 JSON",
    cancel: "取消导出", cancelled: "已取消导出", encoding: "正在编码…",
    limit: "请将时间轴缩短至 30 秒以内。",
    failed: "导出失败，请检查视窗后重试。",
    quota: "帧序列超过 128 MB，请缩短时间轴。",
    latest: "上次预演", download: "重新下载", busy: "编码任务已满，请稍后重试。",
    lens: "变焦参数和时间标记见相机 JSON。",
  },
  ru: {
    title: "Превиз", video: "Экспорт MP4", glb: "Сцена GLB", camera: "Камера JSON",
    cancel: "Отменить экспорт", cancelled: "Экспорт отменён", encoding: "Кодирование…",
    limit: "Сократите длительность до 30 секунд.",
    failed: "Не удалось экспортировать. Проверьте окно просмотра и повторите попытку.",
    quota: "Размер кадров превышает 128 МБ. Сократите длительность.",
    latest: "Последний превиз", download: "Скачать ещё раз", busy: "Кодировщик занят. Повторите попытку позже.",
    lens: "Анимация угла обзора и временные метки находятся в JSON камеры.",
  },
  vi: {
    title: "Diễn thử", video: "Xuất MP4", glb: "Cảnh GLB", camera: "Máy quay JSON",
    cancel: "Hủy xuất", cancelled: "Đã hủy xuất", encoding: "Đang mã hóa…",
    limit: "Hãy rút ngắn thời lượng xuống tối đa 30 giây.",
    failed: "Không thể xuất. Hãy kiểm tra khung nhìn và thử lại.",
    quota: "Chuỗi khung hình vượt quá 128 MB. Hãy rút ngắn thời lượng.",
    latest: "Bản diễn thử gần nhất", download: "Tải lại", busy: "Bộ mã hóa đang bận. Vui lòng thử lại sau.",
    lens: "Góc nhìn thay đổi và các mốc thời gian nằm trong JSON máy quay.",
  },
};

export function messages(language: string) {
  return translations[language.split("-")[0]] ?? en;
}
