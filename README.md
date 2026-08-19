# modelgateway

`modelgateway` 是独立的模型业务网关。首版只接管 MinerU：校验调用方 Bearer Key、限制每个 PDF 最多 40 页，并把合规请求转发给官方 MinerU API。AI 长廊和开发系统都是它的普通调用方。

## 接口

开发调用方的完整参数、响应和错误码说明见 [MinerU PDF 解析接口文档](docs/MINERU_API.md)。

```text
POST /models/mineru/parse
GET  /models/mineru/health
GET  /healthz                    # 仅供宿主机健康检查
```

调用方可见路径不含下划线或横线。内部映射关系为：

```text
/models/mineru/parse -> http://127.0.0.1:18092/file_parse
```

41 页及以上 PDF 返回 HTTP 413：

```json
{
  "error": {
    "code": "pdfPageLimitExceeded",
    "message": "PDF 文件 report.pdf 共 41 页，超过 40 页限制",
    "fileName": "report.pdf",
    "maxPages": 40,
    "actualPages": 41
  }
}
```

多文件请求按每个 PDF 分别检查。非 PDF 文件保持 MinerU 原生行为。请求中的 `server_url` 被禁止，`backend` 固定为 `hybrid-engine`，防止调用方让服务访问任意地址。

## 部署

前置条件：官方 MinerU API 已健康运行在 `127.0.0.1:18092`。

```bash
cd /hc/dsti/qx/Hai/deploy
git clone <MODEL_GATEWAY_REPOSITORY_URL> modelgateway
cd modelgateway
cp .env.example .env
```

编辑 `.env`：

```env
MODEL_GATEWAY_API_KEY=<开发调用使用的Bearer密钥>
MINERU_UPSTREAM_URL=http://127.0.0.1:18092
MINERU_UPSTREAM_API_KEY=
MINERU_MAX_PDF_PAGES=40
```

若 MinerU 原生 API 自身启用了鉴权，把其密钥填入 `MINERU_UPSTREAM_API_KEY`；否则留空。两个密钥可以不同，网关不会把调用方密钥直接透传给上游。

启动：

```bash
bash scripts/deploy.sh
bash scripts/healthcheck.sh
```

合并 [deploy/nginx.conf](deploy/nginx.conf) 中的 `upstream` 和 `location` 到服务器现有 Nginx 配置。不要覆盖原文件，其他模型路由保持不变：

```bash
sudo nginx -t
sudo systemctl reload nginx
```

公网调用：

```bash
curl -fS \
  -H "Authorization: Bearer ${MODEL_GATEWAY_API_KEY}" \
  -F "files=@report.pdf;type=application/pdf" \
  -F "backend=hybrid-engine" \
  -F "return_md=true" \
  http://218.84.111.20:3545/models/mineru/parse
```

## 验证页数边界

```bash
python -m unittest discover -s tests -v
```

必须验证：40 页正常转发、41 页返回 413、损坏 PDF 返回 422、无密钥或错误密钥返回 401。页数超限响应在调用 MinerU 前产生，不占用 MinerU 解析资源。

## 更新与回滚

```bash
git pull --ff-only
docker compose build modelgateway
docker compose up -d --no-build modelgateway
bash scripts/healthcheck.sh
```

发布时建议给镜像和 Git 使用相同版本标签。回滚时切换到上一 Git 标签，将 `MODEL_GATEWAY_IMAGE` 改为上一镜像后重新执行 `docker compose up -d --no-build`。
