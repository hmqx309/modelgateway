# MinerU 文档解析接口文档

## 1. 接口信息

| 项目 | 内容 |
|---|---|
| 接口名称 | MinerU 文档解析 |
| 请求地址 | `POST http://218.84.111.20:3545/models/mineru/parse` |
| 健康检查 | `GET http://218.84.111.20:3545/models/mineru/health` |
| 鉴权方式 | `Authorization: Bearer <API_KEY>` |
| 请求格式 | `multipart/form-data` |
| 响应格式 | JSON，服务端可能启用 gzip 压缩 |
| 建议超时 | 3600 秒 |
| PDF 页数限制 | 每个 PDF 最多 40 页；41 页及以上返回 HTTP 413 |
| 单次文件数 | 默认最多 12 个 |
| 请求体上限 | 当前 Nginx 配置为 100 MB |

接口由独立的 `modelgateway` 提供。调用方不需要 AI 长廊账号、Cookie 或 CSRF Token。

> 当前为 HTTP 内部演示环境。Bearer API Key 会通过明文 HTTP 传输，只适合受控网络；正式对外使用前应配置 HTTPS。

## 2. 鉴权

每次请求必须携带：

```http
Authorization: Bearer <API_KEY>
```

API Key 由运维通过安全渠道提供，不应写入源码、文档、前端页面或日志。缺少或使用错误密钥时返回 HTTP 401。

## 3. 请求参数

Body 类型选择 `form-data`：

| Key | 类型 | 必填 | 推荐 Value | 说明 |
|---|---|---:|---|---|
| `files` | File | 是 | PDF、JPG/JPEG 或 PNG | 字段名必须是复数 `files`，不能写成 `file`；多文件时重复添加该字段 |
| `backend` | Text | 否 | `hybrid-engine` | 当前网关只允许该值；不传时也会使用该值 |
| `return_md` | Text | 否 | `true` | 在结果中返回 Markdown 文本 `md_content` |
| `return_content_list` | Text | 否 | `true` | 返回含页码、类型、坐标等信息的 `content_list` |
| `return_images` | Text | 否 | `true` | 返回解析出的图片数据；响应会明显增大，不需要图片时建议传 `false` |

推荐请求配置：

| Key | 类型 | Value |
|---|---|---|
| `files` | File | PDF、JPG/JPEG 或 PNG |
| `backend` | Text | `hybrid-engine` |
| `return_md` | Text | `true` |
| `return_content_list` | Text | `true` |
| `return_images` | Text | `true` |

补充约束：

- `server_url` 禁止传入。
- `backend` 不能使用 `pipeline`、`hybrid-http-client` 等其他值。
- 多文件请求按每个 PDF 分别检查页数。例如两个 40 页 PDF 可以提交；任意一个达到 41 页时，整个请求被拒绝。
- JPG/JPEG、PNG 图片已通过实际接口测试。图片没有“PDF 页数”概念，因此不执行 40 页检查。
- WebP、TIFF、BMP 等其他图片格式尚未纳入当前验收范围，调用方不要默认其受支持。
- PDF 必须未损坏且能够读取页数。加密 PDF 应先解密再提交。
- `return_images=true` 适合需要还原文档图片的场景；只需要文字和表格时使用 `false` 可以显著减小响应。

## 4. curl 调用示例

### 4.1 单个 PDF

不要手动添加 `Content-Type: multipart/form-data`。`curl -F` 会自动生成正确的 boundary；手动设置可能导致服务端无法读取表单。

```bash
export MODEL_GATEWAY_API_KEY='<API_KEY>'

curl --compressed --fail-with-body \
  --max-time 3600 \
  -H "Authorization: Bearer ${MODEL_GATEWAY_API_KEY}" \
  -F 'files=@./report.pdf;type=application/pdf' \
  -F 'backend=hybrid-engine' \
  -F 'return_md=true' \
  -F 'return_content_list=true' \
  -F 'return_images=true' \
  -o result.json \
  'http://218.84.111.20:3545/models/mineru/parse'
```

`--compressed` 用于自动解压服务端可能返回的 gzip 响应。

### 4.2 多个 PDF

多文件时重复使用 `files`：

```bash
curl --compressed --fail-with-body \
  --max-time 3600 \
  -H "Authorization: Bearer ${MODEL_GATEWAY_API_KEY}" \
  -F 'files=@./report-1.pdf;type=application/pdf' \
  -F 'files=@./report-2.pdf;type=application/pdf' \
  -F 'backend=hybrid-engine' \
  -F 'return_md=true' \
  -F 'return_content_list=true' \
  -F 'return_images=false' \
  -o result.json \
  'http://218.84.111.20:3545/models/mineru/parse'
```

### 4.3 JPG/JPEG 或 PNG 图片

```bash
curl --compressed --fail-with-body \
  --max-time 3600 \
  -H "Authorization: Bearer ${MODEL_GATEWAY_API_KEY}" \
  -F 'files=@./report.jpg;type=image/jpeg' \
  -F 'backend=hybrid-engine' \
  -F 'return_md=true' \
  -F 'return_content_list=true' \
  -F 'return_images=false' \
  -o result.json \
  'http://218.84.111.20:3545/models/mineru/parse'
```

PNG 使用：

```bash
-F 'files=@./report.png;type=image/png'
```

## 5. Postman 配置

1. Method 选择 `POST`。
2. URL 填写 `http://218.84.111.20:3545/models/mineru/parse`。
3. Authorization 选择 `Bearer Token`，填写运维提供的 API Key。
4. Body 选择 `form-data`。
5. `files` 的类型选择 `File`，然后选择 PDF。
6. 其余参数类型选择 `Text`，按第 3 节表格填写。
7. 不要在 Headers 中手动设置 `Content-Type`。

## 6. Python 调用示例

```python
import json
import os
from pathlib import Path

import requests


endpoint = "http://218.84.111.20:3545/models/mineru/parse"
api_key = os.environ["MODEL_GATEWAY_API_KEY"]
pdf_path = Path("report.pdf")

with pdf_path.open("rb") as pdf:
    response = requests.post(
        endpoint,
        headers={"Authorization": f"Bearer {api_key}"},
        files={"files": (pdf_path.name, pdf, "application/pdf")},
        data={
            "backend": "hybrid-engine",
            "return_md": "true",
            "return_content_list": "true",
            "return_images": "true",
        },
        timeout=(30, 3600),
    )

response.raise_for_status()
payload = response.json()

for file_name, result in payload["results"].items():
    markdown = result.get("md_content", "")
    Path(f"{file_name}.md").write_text(markdown, encoding="utf-8")

    # MinerU 3.4.4 当前返回的 content_list 是 JSON 字符串，需再次解析。
    content_list = result.get("content_list", [])
    if isinstance(content_list, str):
        content_list = json.loads(content_list)

    print(file_name, "内容块数量:", len(content_list))
```

`requests` 会自动处理 gzip 响应，无需额外解压代码。

## 7. 成功响应

精简示例：

```json
{
  "task_id": "a0d9fdf7-7b1a-40e7-99f3-d278a4c060e6",
  "status": "completed",
  "backend": "hybrid-engine",
  "file_names": ["report"],
  "error": null,
  "version": "3.4.4",
  "results": {
    "report": {
      "md_content": "# 检查报告\n\n| 项目 | 结果 | 单位 |...",
      "content_list": "[{\"type\":\"text\",\"text\":\"检查报告\",\"bbox\":[...],\"page_idx\":0}]"
    }
  }
}
```

字段说明：

| 字段 | 说明 |
|---|---|
| `status` | `completed` 表示本次同步解析完成 |
| `backend` | 当前固定为 `hybrid-engine` |
| `file_names` | 已处理的文件名列表，通常不含扩展名 |
| `error` | 成功时为 `null` |
| `version` | 上游 MinerU 版本 |
| `results` | 按文件名组织的解析结果；调用方应遍历，不能写死键名 |
| `md_content` | 文档的 Markdown 结果 |
| `content_list` | 版面内容列表；当前为 JSON 字符串，解析后包含 `type`、`bbox`、`page_idx` 等字段 |
| `images` | 当 `return_images=true` 且文档包含可返回图片时，结果中可能包含图片数据；响应体会明显增大 |

`content_list` 中常见内容类型包括：

- `text`：普通文本；
- `table`：表格，通常包含 HTML 格式的 `table_body`；
- `image`：图片；
- `chart`：图表；
- `equation`：公式；
- `header`、`footer`、`page_number`：页眉、页脚和页码。

坐标字段 `bbox` 的格式为 `[x1, y1, x2, y2]`，`page_idx` 从 `0` 开始。

响应中的 `status_url`、`result_url` 属于上游内部字段，调用方不应访问或依赖其中的 `127.0.0.1` 地址。

## 8. 错误响应

### 8.1 PDF 超过 40 页

HTTP 413：

```json
{
  "error": {
    "code": "pdfPageLimitExceeded",
    "message": "PDF 文件 report.pdf 共 43 页，超过 40 页限制",
    "fileName": "report.pdf",
    "maxPages": 40,
    "actualPages": 43
  }
}
```

该错误由网关在调用 MinerU 前返回，不会占用上游解析资源。

### 8.2 常见状态码

| HTTP 状态 | 含义 | 建议处理 |
|---:|---|---|
| `400` | multipart 格式错误、非法 `backend` 或传入了 `server_url` | 修正请求，不要直接重试 |
| `401` | API Key 缺失或错误 | 检查密钥 |
| `413` | PDF 超过 40 页，或请求体超过 Nginx 上限 | 拆分 PDF 或减小请求体 |
| `422` | 没有上传文件，或文件损坏、加密、无法读取 | 修复文件；PDF 加密时先解密 |
| `502` | 网关无法连接 MinerU | 联系运维，可有限重试 |
| `503` | 网关配置不完整或服务不可用 | 联系运维 |
| 其他 `5xx` | MinerU 内部错误 | 保存响应、请求时间和文件 SHA256 后联系运维 |

网关自身错误通常使用：

```json
{"error":{"code":"...","message":"..."}}
```

部分由上游 MinerU 直接返回的参数校验错误可能使用 FastAPI 的 `detail` 数组。调用方应同时兼容两种错误结构。

## 9. 健康检查

```bash
curl --fail-with-body \
  -H "Authorization: Bearer ${MODEL_GATEWAY_API_KEY}" \
  'http://218.84.111.20:3545/models/mineru/health'
```

健康检查成功只能说明网关可以访问 MinerU；正式业务仍应根据解析接口的 HTTP 状态和 `status` 字段判断结果。

## 10. 调用注意事项

- 不要在 URL、日志或错误信息中打印 API Key。
- 不要把完整 PDF 和解析响应记录到普通业务日志，医疗文件应按敏感数据管理。
- 不要自动重试 `400`、`401`、`413`、`422`。
- 对瞬时 `502`、`503` 最多有限重试，并采用退避策略；避免并发重复提交同一份长 PDF。
- 接口返回 HTTP 200 后，还应检查 `status == "completed"` 且 `error == null`。
- 医疗关键字段用于自动入库前，应对项目名、结果、单位、参考范围和异常标记进行业务校验或人工复核。
