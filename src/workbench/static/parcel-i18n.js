(() => {
  const text = {
    title: ["Kowloon Bay", "九龙湾"], language: ["Language", "语言"],
    download: ["Download snapshot", "下载离线快照"], offline: ["Offline snapshot", "离线快照"],
    search: ["Building name or ID", "搜索建筑名称或编号"], focus: ["Locate building", "定位建筑"],
    noResults: ["No matching building", "没有匹配的建筑"], close: ["Close", "关闭"],
    camera: ["Camera controls", "相机控制"], overview: ["Overview", "总览"], top: ["Top", "俯视"],
    zoomIn: ["Zoom in", "放大"], zoomOut: ["Zoom out", "缩小"],
    viewportHelp: ["Kowloon Bay. Click a building to open its runs. Drag to orbit, scroll to zoom.", "九龙湾。点击建筑查看跑测，拖动旋转，滚轮缩放。"],
    changeModel: ["Show available Sim-BIM models", "显示已有 Sim-BIM"],
    loading: ["Loading buildings", "正在加载建筑"], loadError: ["Could not load the map.", "地图加载失败。"],
    geometryError: ["Some models could not be displayed.", "部分模型未能显示。"], retry: ["Retry", "重试"],
    model: ["Model", "模型"], trace: ["Run trajectory", "运行轨迹"], edit: ["Revision", "修订"],
    noRuns: ["No runs in this snapshot.", "本次快照中暂无跑测记录。"],
    failed: ["Failed", "失败"], firstRun: ["Initial build", "原始版本"]
  };
  window.ParcelText = (lang,key) => text[key]?.[lang === "zh-CN" ? 1 : 0] ?? key;
})();
