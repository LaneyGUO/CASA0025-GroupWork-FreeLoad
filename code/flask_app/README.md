# Coffee Plantation Mapper – Flask API

这个子项目把原本运行在 **GEE Code Editor** 里的遥感分析流程（`../CoffeeArea_Freeload_script.js`）改造成一个 **Flask REST API + Leaflet.js 前端**的 WebGIS 应用，用于在面试中演示"前端可视化与后端算法服务集成"的实际经验。

---

## 快速启动

```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 配置 GEE 认证（本地开发用默认凭据）
earthengine authenticate

# 3. 启动 Flask 开发服务器
python app.py
# → 浏览器打开 http://127.0.0.1:5000
```

生产部署时，通过环境变量 `GOOGLE_APPLICATION_CREDENTIALS` 注入服务账号 JSON 密钥，Flask 会自动使用它初始化 EE Python 客户端。

---

## 接口说明

| 路由 | 方法 | 说明 |
|------|------|------|
| `/` | GET | 返回 Leaflet.js 地图页面 |
| `/api/map-layers` | GET | 执行完整分析流程，返回各图层的 GEE 瓦片 URL |
| `/api/area-stats` | GET | 返回 2018–2023 年适宜种植/现有咖啡种植面积（公顷） |
| `/api/classify` | GET | 用自定义时间段重跑随机森林分类，返回瓦片 URL 和整体精度 |

---

## 架构图

```
浏览器 (Leaflet.js)
    │  GET /api/map-layers?start=2022-01-01&end=2022-12-31
    ▼
Flask (app.py)
    │  ee.Image.getMapId(vis_params) → XYZ 瓦片 URL 字符串
    ▼
Google Earth Engine 云端
    │  Sentinel-2 合成 → NDVI/NDWI/NDMI 掩膜
    │  坡度/高程/温度筛选 → 适宜性掩膜
    │  500 棵决策树随机森林分类
    ▼
瓦片由 EE 直接推送到浏览器（Flask 只传 URL，不转发栅格数据）
```

---

## 面试答案

> **"你有 WebGIS 开发经验（GEE 工具），能否谈谈你对前端可视化与后端算法服务（如 Flask API）集成的理解？"**

我在这个项目里做的是东帝汶 Ermera 地区的咖啡种植区识别，用 GEE 做遥感分析——Sentinel-2 合成、NDVI/NDWI/NDMI 掩膜过滤植被和水体，再叠加高程、坡度、MODIS 地表温度的约束，最后跑一个 500 棵决策树的随机森林分类器，把像元分成咖啡地、森林和城镇三类。

GEE 自带的 Code Editor 界面交互方式比较固定，只能用它内置的 `ui.Panel`、`ui.Slider` 这些组件，没法接入自定义前端。如果想做一个标准的 Web 应用，比如用 Leaflet 渲染地图、Chart.js 画面积统计折线图，就需要把 GEE 的计算结果暴露出来。这时候 Flask 就是中间那层桥梁。

具体做法是这样的：在 Flask 端用 GEE 的 Python 客户端（`earthengine-api`）执行分析，计算完成后调用 `image.getMapId(vis_params)`，它会返回一个 XYZ 瓦片的 URL 模板——格式就是标准的 `…/tiles/{z}/{x}/{y}`。Flask 把这个 URL 字符串通过 `/api/map-layers` 接口返回给前端，前端直接用 `L.tileLayer(url)` 加载，用户看到的渲染效果和 GEE App 里完全一样，但前端的 UI 和交互逻辑全部自己控制了。

有一点要特别注意：随机森林训练在 GEE 服务端要跑几十秒，Flask 这层只是触发任务、等返回，直接同步等会导致请求超时。实际项目里要么把耗时操作拆成异步任务（比如用 Celery），要么先返回一个任务 ID，让前端轮询状态。面积统计这种轻量结果就简单很多，直接序列化成 JSON 从 `/api/area-stats` 返回，前端拿到数据就能画图。

整体来说，这套架构的核心逻辑是：**GEE 负责遥感计算，Flask 负责封装和路由，前端负责可视化和交互**。GEE 的云算力完全不变，但前端的自由度大了很多，也更容易跟其他系统集成。
