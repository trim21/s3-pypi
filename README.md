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

## Use with pip

```bash
pip install mypkg --index-url https://my-bucket.s3.amazonaws.com/simple/
```

Bucket must have static website hosting enabled and public read access.
