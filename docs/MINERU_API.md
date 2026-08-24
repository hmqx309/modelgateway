# MinerU 文档解析接口文档

## 1. 接口信息

| 项目       | 内容                                                                                                   |
| -------- | ---------------------------------------------------------------------------------------------------- |
| 接口名称     | MinerU 文档解析                                                                                          |
| 请求地址     | `POST http://218.84.111.20:3545/api/v1/mineru/parse`                                                 |
| 健康检查     | `GET http://218.84.111.20:3545/api/v1/mineru/health`                                                 |
| 鉴权方式     | `Authorization: Bearer <API_KEY>`                                                                    |
| 请求格式     | `application/json`                                                                                   |
| 输入文件     | 一个 HTTP 或 HTTPS 文件地址                                                                                 |
| 默认响应     | JSON，服务端可能启用 gzip 压缩；网关会移除 MinerU 内部 `status_url`、`result_url` 字段，任务时间使用东八区 `YYYY-MM-DD HH:MM:SS` 格式 |
| 建议调用超时   | 3900 秒                                                                                               |
| 远程下载超时   | 默认 300 秒                                                                                             |
| 远程文件大小   | 默认最大 100 MiB                                                                                         |
| PDF 页数限制 | 原始 PDF 最多 40 页；41 页及以上返回 HTTP 413                                                                    |

## 2. 鉴权

每次请求必须携带：

```http
Authorization: Bearer <API_KEY>
```

API Key 由运维通过安全渠道提供，不应写入源码、URL 或日志。缺少或使用错误密钥时返回 HTTP 401。

每个响应均包含：

```http
X-Request-Id: <request-id>
```

调用失败时应保存该 ID，方便运维检索网关日志。

## 3. 请求参数

最小请求体：

```json
{
  "file_url": "https://files.example.com/report.pdf"
}
```

参数表：

| 参数                              | 类型       | 必填  | 默认值             | 说明                                                 |
| ------------------------------- | -------- | ---:| --------------- | -------------------------------------------------- |
| `file_url`                      | string   | 是   | 无               | 单个 HTTP/HTTPS 文件地址，最长 4096 字符                      |
| `backend`                       | string   | 否   | `hybrid-engine` | 当前只允许 `hybrid-engine`                              |
| `effort`                        | string   | 否   | `medium`        | `medium` 或 `high`；`high` 更慢但适合复杂版面和图表              |
| `parse_method`                  | string   | 否   | `auto`          | `auto`、`txt` 或 `ocr`                               |
| `formula_enable`                | boolean  | 否   | `false`         | 是否启用公式解析；医院检验检查报告默认关闭                              |
| `table_enable`                  | boolean  | 否   | `true`          | 是否恢复表格结构                                           |
| `image_analysis`                | boolean  | 否   | `false`         | 是否分析图片/图表语义；只有 `effort=high` 时开启才有效                |
| `return_md`                     | boolean  | 否   | `true`          | 返回 Markdown `md_content`                           |
| `return_middle_json`            | boolean  | 否   | `false`         | 返回 MinerU 中间结构，主要用于调试                              |
| `return_model_output`           | boolean  | 否   | `false`         | 返回模型原始输出，主要用于调试                                    |
| `return_content_list`           | boolean  | 否   | `false`         | 返回含页码、类型和坐标的结构化内容列表                                |
| `return_images`                 | boolean  | 否   | `false`         | 返回提取图片；JSON 模式会显著增大响应体                             |
| `response_format_zip`           | boolean  | 否   | `false`         | 为 `true` 时响应为 ZIP，而不是 JSON                         |
| `return_original_file`          | boolean  | 否   | `false`         | 仅在 ZIP 模式有效，将处理后的原始文件加入 ZIP                        |
| `client_side_output_generation` | boolean  | 否   | `false`         | 高级参数；由调用方生成最终 Markdown/content list                |
| `start_page_id`                 | integer  | 否   | `0`             | 起始页，从 0 开始，必须大于等于 0                                |
| `end_page_id`                   | integer  | 否   | `99999`         | 结束页，从 0 开始且包含该页，不能小于起始页                            |
| `lang_list`                     | string[] | 否   | `["ch"]`        | MinerU 语言参数；当前 hybrid 后端不会像 pipeline 一样据此切换 OCR 模型 |

### 默认配置

默认值针对医院检验、检查报告：

```json
{
  "backend": "hybrid-engine",
  "effort": "medium",
  "parse_method": "auto",
  "formula_enable": false,
  "table_enable": true,
  "image_analysis": false,
  "return_md": true,
  "return_middle_json": false,
  "return_model_output": false,
  "return_content_list": false,
  "return_images": false,
  "response_format_zip": false,
  "return_original_file": false,
  "client_side_output_generation": false,
  "start_page_id": 0,
  "end_page_id": 99999,
  "lang_list": ["ch"]
}
```

复杂图表或复杂版面需要图像分析时，同时设置：

```json
{
  "effort": "high",
  "image_analysis": true
}
```

`effort=medium` 会由 MinerU 强制关闭图片/图表分析，即使传入 `image_analysis=true`。

## 4. 文件地址与限制

支持 `http://` 和 `https://`。当前没有配置文件服务器白名单，但网关保留以下必要限制：

- 禁止 `file://`、`ftp://`、`data:` 等其他协议；
- 禁止 URL 内嵌用户名或密码；
- 禁止回环、链路本地、组播、未指定和保留 IP，包括 `localhost`、`127.0.0.1` 和 `169.254.169.254`；
- 允许正常的内网文件服务器地址；
- 最多跟随 3 次重定向，每次重定向都会重新校验目标地址；
- 不允许调用方传入远程请求头，带鉴权的文件应使用有时效的签名 URL。

网关按 1 MiB 数据块流式下载到临时磁盘，不把整个文件加载到内存。它同时检查响应头 `Content-Length` 和实际下载字节数，默认超过 100 MiB 返回 HTTP 413。

URL 可以没有文件后缀。网关会综合使用文件特征、`Content-Type`、`Content-Disposition` 和 URL 路径判断文件名及类型。MinerU 3.4.4 支持 PDF、常见图片、DOCX、PPTX 和 XLSX；当前自动化验收覆盖 PDF 和 JPEG。

PDF 必须未损坏且能够读取页数。加密 PDF 应先解密。`start_page_id`、`end_page_id` 不能绕过 40 页限制，因为网关检查的是原始 PDF 总页数。

## 5. curl 示例

### 5.1 使用默认配置

```bash
export MODEL_GATEWAY_API_KEY='<API_KEY>'

curl --compressed --fail-with-body \
  --max-time 3900 \
  -H "Authorization: Bearer ${MODEL_GATEWAY_API_KEY}" \
  -H "Content-Type: application/json" \
  --data '{"file_url":"https://files.example.com/report.pdf"}' \
  -o result.json \
  'http://218.84.111.20:3545/api/v1/mineru/parse'
```

### 5.2 高精度图表解析

```bash
curl --compressed --fail-with-body \
  --max-time 3900 \
  -H "Authorization: Bearer ${MODEL_GATEWAY_API_KEY}" \
  -H "Content-Type: application/json" \
  --data '{
    "file_url": "https://files.example.com/chart-report.pdf",
    "effort": "high",
    "image_analysis": true,
    "formula_enable": false,
    "table_enable": true,
    "return_images": true
  }' \
  -o result.json \
  'http://218.84.111.20:3545/api/v1/mineru/parse'
```

### 5.3 ZIP 响应

```bash
curl --fail-with-body \
  --max-time 3900 \
  -H "Authorization: Bearer ${MODEL_GATEWAY_API_KEY}" \
  -H "Content-Type: application/json" \
  --data '{
    "file_url": "https://files.example.com/report.pdf",
    "response_format_zip": true,
    "return_images": true,
    "return_original_file": true
  }' \
  -o result.zip \
  'http://218.84.111.20:3545/api/v1/mineru/parse'
```

## 6. Postman 配置

1. Method 选择 `POST`。
2. URL 填写 `http://218.84.111.20:3545/api/v1/mineru/parse`。
3. Authorization 选择 `Bearer Token`，填写运维提供的 API Key。
4. Body 选择 `raw`。
5. 格式选择 `JSON`。
6. 填写 `{"file_url":"https://files.example.com/report.pdf"}`。

不要再选择 `form-data`，也不要添加 `files` 字段。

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

| 字段             | 说明                                            |
| -------------- | --------------------------------------------- |
| `status`       | `completed` 表示本次同步解析完成                        |
| `backend`      | 当前固定为 `hybrid-engine`                         |
| `file_names`   | 已处理的文件名列表，通常不含扩展名                             |
| `error`        | 成功时为 `null`                                   |
| `version`      | 上游 MinerU 版本                                  |
| `results`      | 按文件名组织的解析结果，调用方应遍历，不能写死键名                     |
| `md_content`   | 文档的 Markdown 结果                               |
| `content_list` | JSON 字符串；再次解析后包含 `type`、`bbox`、`page_idx` 等字段 |
| `images`       | `return_images=true` 时可能返回 Base64 图片，响应体会明显增大 |

## 8. 错误响应

网关错误格式统一为：

```json
{
  "error": {
    "code": "...",
    "message": "..."
  }
}
```

常见错误：

| HTTP 状态 | `code` 示例                | 含义                  |
| -------:| ------------------------ | ------------------- |
| `400`   | `invalidRequest`         | JSON、字段类型或参数值错误     |
| `400`   | `invalidFileUrl`         | 不是有效的 HTTP/HTTPS 地址 |
| `400`   | `remoteUrlNotAllowed`    | 目标属于禁止访问的地址范围       |
| `401`   | `invalidApiKey`          | API Key 缺失或错误       |
| `413`   | `remoteFileTooLarge`     | 远程文件超过 100 MiB 默认限制 |
| `413`   | `pdfPageLimitExceeded`   | 原始 PDF 超过 40 页      |
| `422`   | `remoteFileNotFound`     | 文件服务器返回 404         |
| `422`   | `remoteFileAccessDenied` | 文件服务器返回 401 或 403   |
| `422`   | `unsupportedRemoteFile`  | 下载内容不是支持的文档类型       |
| `422`   | `unprocessableDocument`  | PDF 损坏、加密或无法读取      |
| `502`   | `remoteFileUnavailable`  | 无法连接文件服务器           |
| `502`   | `upstreamUnavailable`    | 无法连接 MinerU         |
| `504`   | `remoteFileTimeout`      | 下载阶段连接、读取或总时间超时     |

PDF 超限示例：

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

## 9. 健康检查

```bash
curl --fail-with-body \
  -H "Authorization: Bearer ${MODEL_GATEWAY_API_KEY}" \
  'http://218.84.111.20:3545/api/v1/mineru/health'
```

健康检查成功只说明网关可以访问 MinerU。正式业务仍应根据解析接口 HTTP 状态、`status` 和 `error` 判断结果。
