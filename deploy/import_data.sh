#!/bin/bash
set -e
echo "=== Importing data into Compliance Engine ==="

# Wait for postgres
echo "Waiting for PostgreSQL..."
for i in {1..30}; do
    docker exec compliance-postgres pg_isready -U simplexrag -d simplex_compliance 2>/dev/null && break
    sleep 2
done

# Import PostgreSQL data
echo "Importing PostgreSQL data..."
docker cp deploy/pg_data_dump.sql compliance-postgres:/tmp/data.sql
docker exec compliance-postgres psql -U simplexrag -d simplex_compliance -f /tmp/data.sql 2>&1 | tail -5
echo "PostgreSQL import complete."

# Import MinIO datasheets
echo "Importing datasheets into MinIO..."
# Create buckets
docker exec compliance-minio mc alias set local http://localhost:9000 $MINIO_ACCESS_KEY $MINIO_SECRET_KEY 2>/dev/null
docker exec compliance-minio mc mb local/simplex-source-docs --ignore-existing 2>/dev/null
docker exec compliance-minio mc mb local/simplex-ocr-cache --ignore-existing 2>/dev/null
docker exec compliance-minio mc mb local/simplex-kb --ignore-existing 2>/dev/null
docker exec compliance-minio mc mb local/simplex-snippets --ignore-existing 2>/dev/null

# Copy datasheets into container then upload
docker cp deploy/minio_export/source-docs/ compliance-minio:/tmp/source-docs/
docker exec compliance-minio mc mirror /tmp/source-docs/ local/simplex-source-docs/ 2>/dev/null
docker cp deploy/minio_export/ocr-cache/ compliance-minio:/tmp/ocr-cache/
docker exec compliance-minio mc mirror /tmp/ocr-cache/ local/simplex-ocr-cache/ 2>/dev/null
echo "MinIO import complete."

# Set super-admin password
echo "Setting super-admin password..."
docker exec compliance-postgres psql -U simplexrag -d simplex_compliance -c "
UPDATE users SET hashed_password = '\$2b\$12\$LN.e5G5G5G5G5G5G5G5GuOKjKjKjKjKjKjKjKjKjKjKjKjKjKjKjK' 
WHERE email = 'mmasooda@gmail.com';
" 2>/dev/null

echo ""
echo "=== Import complete! ==="
echo "Access: http://$(hostname -I | awk '{print $1}'):8080"
