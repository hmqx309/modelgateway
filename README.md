# modelgateway

`modelgateway` 是独立的模型业务网关。当前接管 MinerU：校验调用方 Bearer Key，从调用方提供的单个 HTTP/HTTPS 文件地址流式下载文档，限制 PDF 最多 40 页，然后将临时文件转发给官方 MinerU API。

## 接口

完整参数、响应和错误码见 [MinerU 文档解析接口文档](docs/MINERU_API.md)。

```text
POST /api/v1/mineru/parse
GET  /api/v1/mineru/health
GET  /healthz                    # 仅供宿主机健康检查
```

`POST /api/v1/mineru/parse` 只接受 JSON 和一个 `file_url`，不再接受调用方直接上传文件：

```json
{
  "file_url": "https://files.example.com/report.pdf"
}
```

默认参数针对医院检验、检查报告：

```text
backend=hybrid-engine
effort=medium
parse_method=auto
formula_enable=false
table_enable=true
image_analysis=false
return_md=true
return_content_list=false
return_images=false
```

网关不会把整个远程文件加载到内存，而是按块写入临时目录。单文件默认最大 100 MiB；41 页及以上 PDF 在调用 MinerU 前返回 HTTP 413。请求结束后删除临时文件，启动时也会清理超过两小时的残留 `.part` 文件。

## 部署

前置条件：官方 MinerU API 已健康运行在 `127.0.0.1:18092`。

```bash
cd /hc/dsti/qx/Hai/deploy
git clone <MODEL_GATEWAY_REPOSITORY_URL> modelgateway
cd modelgateway
cp .env.example .env
```

编辑 `.env`，至少设置调用方 API Key，并确认持久化目录：

```env
MODEL_GATEWAY_IMAGE=healthcloud/modelgateway:2.0.0
MODEL_GATEWAY_API_KEY=<开发调用使用的Bearer密钥>
MINERU_UPSTREAM_URL=http://127.0.0.1:18092
MINERU_UPSTREAM_API_KEY=
MINERU_MAX_PDF_PAGES=40

MODEL_GATEWAY_DOWNLOAD_HOST_DIR=/hc/data/modelgateway/downloads
MODEL_GATEWAY_LOG_HOST_DIR=/hc/data/modelgateway/logs
```

若 MinerU 原生 API 启用了鉴权，把其密钥填入 `MINERU_UPSTREAM_API_KEY`；否则留空。调用方密钥不会透传给上游。

启动并检查：

```bash
bash scripts/deploy.sh
bash scripts/healthcheck.sh
```

部署脚本会创建宿主机下载和日志目录。容器内对应路径为：

```text
/var/lib/modelgateway/downloads
/var/log/modelgateway/modelgateway.log
```

合并 [deploy/nginx.conf](deploy/nginx.conf) 中的 `upstream` 和 `location` 到服务器现有 Nginx 配置，不要覆盖其他模型路由：

```bash
sudo nginx -t
sudo systemctl reload nginx
```

调用示例：

```bash
curl --compressed --fail-with-body \
  --max-time 3900 \
  -H "Authorization: Bearer ${MODEL_GATEWAY_API_KEY}" \
  -H "Content-Type: application/json" \
  --data '{"file_url":"https://files.example.com/report.pdf"}' \
  -o result.json \
  http://218.84.111.20:3545/api/v1/mineru/parse
```

## 日志

应用日志同时输出到容器标准输出和持久化文件。默认每个文件最大 50 MiB，保留 10 份：

```bash
docker logs --tail 100 -f modelgateway
tail -f /hc/data/modelgateway/logs/modelgateway.log
grep 'requestId=<响应头中的ID>' /hc/data/modelgateway/logs/modelgateway.log
```

日志记录请求 ID、远程主机、URL 哈希、下载字节数、PDF 页数、下载/解析耗时和状态码，不记录 API Key、URL 查询参数、OCR 正文或 Base64 图片。

## 验证

```bash
python -m unittest discover -s tests -v
docker compose config
```

测试覆盖 JSON 契约、默认参数、HTTP/HTTPS URL、重定向、PDF 40/41 页边界、远程文件大小限制、图片、损坏文件、ZIP 响应和临时文件清理。

## 更新与回滚

```bash
git pull --ff-only
docker compose build modelgateway
docker compose up -d --no-build modelgateway
bash scripts/healthcheck.sh
```

发布时建议 Git 标签与镜像标签一致。此次 `2.0.0` 将外部请求由 multipart 文件上传改为 JSON 单 URL，回滚到 `1.0.0` 时调用方也必须恢复旧请求格式。
