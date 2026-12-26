# s3-pypi

Use S3 (or any OpenDAL-supported storage) as a private PyPI registry.

Upload wheels and get PEP 503-compliant static `index.html` pages — all links
use relative paths, so the registry works at any URL with zero configuration.

## Quickstart

```bash
# Full bucket scan + reindex
s3-pypi reindex s3://my-bucket?region=us-east-1 --full

# Rebuild index from cache
s3-pypi reindex s3://my-bucket?region=us-east-1

# Upload a single wheel (incremental index update)
s3-pypi upload ./dist/mypkg-1.0.0-py3-none-any.whl s3://my-bucket?region=us-east-1

# Delete a wheel
s3-pypi delete mypkg-1.0.0-py3-none-any.whl s3://my-bucket?region=us-east-1
```

## Storage backends

Any [OpenDAL](https://opendal.apache.org) service works:

```
s3://bucket?region=us-east-1
s3://bucket?endpoint=http://localhost:9000&region=us-east-1
./local-directory
```

## Use with pip and uv

With static website hosting enabled (index document `index.html`) and public read access,
point clients at the **website** endpoint (not the S3 REST endpoint):

```bash
pip install mypkg --index-url http://my-bucket.s3-website-us-east-1.amazonaws.com/simple/
uv pip install mypkg --index-url http://my-bucket.s3-website-us-east-1.amazonaws.com/simple/
```

### S3-compatible gateways (Silo, MinIO, R2)

S3 API endpoints serve exact object keys and do not resolve `/simple/<pkg>/` to
`index.html`. [`examples/Caddyfile`](examples/Caddyfile) is a minimal HTML gateway that
rewrites Simple API paths to `index.html` object keys and reverse-proxies GET/HEAD
requests to S3 (the bucket must allow anonymous GET):

```bash
S3_UPSTREAM=http://127.0.0.1:9000 S3_BUCKET=pypi \
  caddy run --config examples/Caddyfile

pip install mypkg --index-url http://127.0.0.1:8080/simple/
uv pip install mypkg --index-url http://127.0.0.1:8080/simple/
```

The same file works unmodified in a container by mounting it to `/etc/caddy/Caddyfile`.
