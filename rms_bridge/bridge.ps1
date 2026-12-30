param(
  [ValidateSet("test","schema","product-schema","database-schema","database-tables","database-access","database-relations","migration-discovery","product-web-diagnostic","table-preview","table-count","customers-preview","customers-export","product-export","snapshot")]
  [string]$Action = "test",
  [string]$ConfigPath = "$PSScriptRoot\config.json",
  [string]$TableName = "",
  [int]$PreviewRows = 25,
  [string]$ProductExportPath = "$PSScriptRoot\exports\HCDB Test Items.csv",
  [string]$CustomerExportPath = "$PSScriptRoot\exports\RMS Customers.csv"
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $ConfigPath)) {
  throw "Missing config file: $ConfigPath. Copy config.example.json to config.json and fill in the values."
}

$config = Get-Content $ConfigPath -Raw | ConvertFrom-Json

function New-SqlConnection {
  $builder = New-Object System.Data.SqlClient.SqlConnectionStringBuilder
  $builder["Data Source"] = $config.sqlServer
  $builder["Initial Catalog"] = $config.database
  $builder["User ID"] = $config.sqlUser
  $builder["Password"] = $config.sqlPassword
  $builder["Integrated Security"] = $false
  $builder["Encrypt"] = $false
  $builder["TrustServerCertificate"] = $true
  $builder["Connect Timeout"] = 10
  return New-Object System.Data.SqlClient.SqlConnection($builder.ConnectionString)
}

function Invoke-SqlRows([string]$Query) {
  $conn = New-SqlConnection
  try {
    $conn.Open()
    $cmd = $conn.CreateCommand()
    $cmd.CommandText = $Query
    $cmd.CommandTimeout = 60
    $reader = $cmd.ExecuteReader()
    $rows = @()
    while ($reader.Read()) {
      $obj = [ordered]@{}
      for ($i = 0; $i -lt $reader.FieldCount; $i++) {
        $name = $reader.GetName($i)
        $value = if ($reader.IsDBNull($i)) { $null } else { $reader.GetValue($i) }
        if ($value -is [DateTime]) { $value = $value.ToString("o") }
        $obj[$name] = $value
      }
      $rows += [pscustomobject]$obj
    }
    $reader.Close()
    return $rows
  } finally {
    if ($conn.State -ne "Closed") { $conn.Close() }
  }
}

function Resolve-SafeTableName([string]$RequestedTable) {
  $name = [string]$RequestedTable
  if ([string]::IsNullOrWhiteSpace($name)) { throw "TableName is required." }
  $escaped = $name.Replace("'", "''")
  $rows = @(Invoke-SqlRows "SELECT TABLE_SCHEMA, TABLE_NAME FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME = '$escaped';")
  if ($rows.Count -eq 0) { throw "Unknown RMS table or view: $name" }
  if ($rows.Count -gt 1) { throw "Table name is ambiguous across schemas: $name" }
  $schema = [string]$rows[0].TABLE_SCHEMA
  $table = [string]$rows[0].TABLE_NAME
  return "[" + $schema.Replace("]", "]]") + "].[" + $table.Replace("]", "]]") + "]"
}

function Invoke-BridgePost([hashtable]$Body) {
  $headers = @{ "x-admin-key" = $config.apiKey }
  $json = $Body | ConvertTo-Json -Depth 8 -Compress
  $uri = "$($config.apiBaseUrl.TrimEnd('/'))/admin/migration/rms-snapshot"
  return Invoke-RestMethod -Method Post -Uri $uri -Headers $headers -ContentType "application/json" -Body $json
}

$customerQuery = @"
SELECT
    C.ID                 AS RMSCustomerID,
    C.AccountNumber,
    C.Employee,
    C.FirstName,
    C.LastName,
    C.Company,
    C.EmailAddress,
    C.PhoneNumber,
    C.FaxNumber,
    C.Address,
    C.Address2,
    C.City,
    C.State,
    C.Zip,
    C.Country,
    C.TaxNumber,
    C.TaxExempt,
    C.AccountBalance,
    C.TotalSales,
    C.AccountOpened,
    C.LastVisit,
    C.TotalVisits,
    C.TotalSavings,
    C.CurrentDiscount    AS LegacyDiscount,
    C.Vouchers,
    C.LastUpdated
FROM Customer C
ORDER BY C.ID;
"@

# Customer export for the LS: importer "Customers" tab. Read-only. Column names match what
# RMS Migration Engine.gs reads; money is cast to two decimals so balances parse exactly.
$customerExportQuery = @"
SELECT
    C.ID                                       AS RMSCustomerID,
    C.FirstName,
    C.LastName,
    C.Company,
    C.Title,
    C.EmailAddress,
    C.PhoneNumber,
    C.FaxNumber,
    C.Address,
    C.Address2,
    C.City,
    C.State,
    C.Zip,
    C.Country,
    C.TaxNumber,
    C.TaxExempt,
    CAST(C.AccountBalance AS decimal(14,2))    AS AccountBalance,
    CAST(C.TotalSales AS decimal(14,2))        AS TotalSales,
    C.AccountOpened,
    C.LastVisit,
    C.TotalVisits,
    CAST(C.TotalSavings AS decimal(14,2))      AS TotalSavings,
    C.CurrentDiscount,
    CAST(C.Vouchers AS decimal(14,2))          AS Vouchers,
    C.Employee,
    C.LastUpdated
FROM Customer C
ORDER BY C.ID;
"@

$productExportQuery = @"
SELECT
    I.ID                                      AS RMS_ItemID,
    I.ItemLookupCode                          AS RMS_SKU,
    I.Description                             AS RMS_Description,
    I.DepartmentID                            AS RMS_DepartmentID,
    D.Name                                    AS RMS_Department,
    D.Code                                    AS RMS_DepartmentCode,
    I.CategoryID                              AS RMS_CategoryID,
    C.Name                                    AS RMS_Category,
    C.Code                                    AS RMS_CategoryCode,
    I.SupplierID                              AS RMS_SupplierID,
    S.SupplierName                            AS RMS_Supplier,
    S.Code                                    AS RMS_SupplierCode,
    PSL.ReorderNumber                         AS RMS_SupplierItemCode,
    PSL.Cost                                  AS RMS_SupplierListCost,
    I.Cost,
    I.LastCost,
    I.ReplacementCost,
    I.Price                                   AS RetailPrice,
    I.MSRP,
    I.Quantity                                AS RMS_Quantity,
    I.ReorderPoint                            AS RMS_ReorderPoint,
    I.RestockLevel                            AS RMS_RestockLevel,
    I.LastSold,
    I.LastReceived,
    I.DateCreated,
    I.LastUpdated,
    I.Inactive,
    I.DoNotOrder,
    I.ExtendedDescription,
    PAM.WebDescription                       AS RMS_WebDescription,
    I.SubDescription1,
    I.SubDescription2,
    I.SubDescription3                         AS Brand,
    I.SubDescription3,
    I.PictureName,
    I.Weight,
    BAR.PrimaryBarcode                        AS RMS_UPC,
    ALS.AllAliases                            AS RMS_Aliases
FROM Item I
LEFT JOIN Department D ON D.ID = I.DepartmentID
LEFT JOIN Category C ON C.ID = I.CategoryID
LEFT JOIN Supplier S ON S.ID = I.SupplierID
LEFT JOIN HQcorp.dbo.nitroasl_pamtable PAM ON PAM.ItemID = I.HQID
OUTER APPLY (
    SELECT TOP 1
        SL.ReorderNumber,
        SL.Cost
    FROM SupplierList SL
    WHERE SL.ItemID = I.ID
      AND SL.SupplierID = I.SupplierID
    ORDER BY SL.ID
) PSL
OUTER APPLY (
    SELECT TOP 1 A.Alias AS PrimaryBarcode
    FROM Alias A
    WHERE A.ItemID = I.ID
      AND A.Alias IS NOT NULL
      AND LTRIM(RTRIM(A.Alias)) <> ''
      AND A.Alias NOT LIKE '%[^0-9]%'
      AND LEN(LTRIM(RTRIM(A.Alias))) IN (8, 12, 13, 14)
    ORDER BY
      CASE LEN(LTRIM(RTRIM(A.Alias)))
        WHEN 12 THEN 1
        WHEN 13 THEN 2
        WHEN 14 THEN 3
        WHEN 8 THEN 4
        ELSE 9
      END,
      A.ID
) BAR
OUTER APPLY (
    SELECT STUFF((
        SELECT '|' + REPLACE(LTRIM(RTRIM(A2.Alias)), '|', '')
        FROM Alias A2
        WHERE A2.ItemID = I.ID
          AND A2.Alias IS NOT NULL
          AND LTRIM(RTRIM(A2.Alias)) <> ''
        ORDER BY A2.ID
        FOR XML PATH(''), TYPE
    ).value('.', 'nvarchar(max)'), 1, 1, '') AS AllAliases
) ALS
ORDER BY I.ID;
"@

$transactionQuery = @"
SELECT
    T.CustomerID                                  AS RMSCustomerID,
    T.StoreID,
    T.BatchNumber,
    T.TransactionNumber,
    T.Time                                        AS SaleDate,
    CAST(T.Total AS decimal(14,2))                 AS GrossTotal,
    CAST(ISNULL(T.SalesTax, 0) AS decimal(14,2))  AS SalesTax,
    CAST(T.Total - ISNULL(T.SalesTax, 0) AS decimal(14,2)) AS PretaxAmount
FROM PUBLIC_Transaction T
JOIN Customer C ON C.ID = T.CustomerID
WHERE
    T.CustomerID IS NOT NULL
    AND T.CustomerID <> 0
    AND T.Time >= DATEADD(day, -91, GETDATE())
    AND T.Time <= GETDATE()
    AND ISNULL(C.Employee, 0) <> 1
ORDER BY
    T.CustomerID,
    T.Time,
    T.TransactionNumber;
"@

switch ($Action) {
  "test" {
    $row = Invoke-SqlRows "SELECT DB_NAME() AS DatabaseName, @@SERVERNAME AS ServerName, @@VERSION AS SqlVersion;"
    Write-Host "SQL connection succeeded." -ForegroundColor Green
    $row | Format-List
    $health = Invoke-RestMethod -Method Get -Uri "$($config.apiBaseUrl.TrimEnd('/'))/health"
    Write-Host "Railway API connection succeeded." -ForegroundColor Green
    $health | Format-List
  }

  "schema" {
    $q = @"
SELECT TABLE_NAME, COLUMN_NAME, DATA_TYPE
FROM INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_NAME IN ('Customer','PUBLIC_Transaction')
ORDER BY TABLE_NAME, ORDINAL_POSITION;
"@
    Invoke-SqlRows $q | Format-Table -AutoSize
  }

  "product-schema" {
    $q = @"
SELECT
    TABLE_NAME,
    COLUMN_NAME,
    DATA_TYPE,
    CHARACTER_MAXIMUM_LENGTH
FROM INFORMATION_SCHEMA.COLUMNS
WHERE
    TABLE_NAME LIKE '%Item%'
    OR TABLE_NAME LIKE '%Product%'
    OR TABLE_NAME LIKE '%Inventory%'
    OR TABLE_NAME LIKE '%Supplier%'
    OR TABLE_NAME LIKE '%Department%'
    OR TABLE_NAME LIKE '%Category%'
    OR TABLE_NAME LIKE '%Purchase%'
    OR TABLE_NAME LIKE '%Transaction%'
    OR COLUMN_NAME LIKE '%Reorder%'
    OR COLUMN_NAME LIKE '%Restock%'
    OR COLUMN_NAME LIKE '%Quantity%'
    OR COLUMN_NAME LIKE '%Qty%'
    OR COLUMN_NAME LIKE '%OnHand%'
    OR COLUMN_NAME LIKE '%OnOrder%'
    OR COLUMN_NAME LIKE '%Supplier%'
    OR COLUMN_NAME LIKE '%Department%'
    OR COLUMN_NAME LIKE '%Category%'
    OR COLUMN_NAME LIKE '%Discontinued%'
    OR COLUMN_NAME LIKE '%Inactive%'
    OR COLUMN_NAME LIKE '%LastSold%'
    OR COLUMN_NAME LIKE '%LastSale%'
    OR COLUMN_NAME LIKE '%LastReceived%'
    OR COLUMN_NAME LIKE '%LastPurchase%'
    OR COLUMN_NAME LIKE '%Cost%'
    OR COLUMN_NAME LIKE '%Price%'
ORDER BY TABLE_NAME, ORDINAL_POSITION;
"@
    $rows = @(Invoke-SqlRows $q)
    Write-Host "Product/inventory schema candidates: $($rows.Count)" -ForegroundColor Green
    $rows | Format-Table -AutoSize
  }

  "database-schema" {
    $q = @"
SELECT
    T.TABLE_SCHEMA,
    T.TABLE_NAME,
    T.TABLE_TYPE,
    C.ORDINAL_POSITION,
    C.COLUMN_NAME,
    C.DATA_TYPE,
    C.CHARACTER_MAXIMUM_LENGTH,
    C.NUMERIC_PRECISION,
    C.NUMERIC_SCALE,
    C.IS_NULLABLE
FROM INFORMATION_SCHEMA.TABLES T
LEFT JOIN INFORMATION_SCHEMA.COLUMNS C
  ON C.TABLE_SCHEMA=T.TABLE_SCHEMA AND C.TABLE_NAME=T.TABLE_NAME
ORDER BY T.TABLE_SCHEMA,T.TABLE_NAME,C.ORDINAL_POSITION;
"@
    $rows=@(Invoke-SqlRows $q)
    Write-Host "Database schema rows: $($rows.Count)" -ForegroundColor Green
    $rows | Format-Table -AutoSize
  }

  "database-tables" {
    $q = @"
SELECT
    TABLE_SCHEMA,
    TABLE_NAME,
    TABLE_TYPE
FROM INFORMATION_SCHEMA.TABLES
ORDER BY TABLE_SCHEMA,TABLE_NAME;
"@
    $rows=@(Invoke-SqlRows $q)
    Write-Host "Tables/views found: $($rows.Count)" -ForegroundColor Green
    $rows | Format-Table -AutoSize
  }

  "database-access" {
    $q = @"
SELECT
    T.TABLE_SCHEMA,
    T.TABLE_NAME,
    T.TABLE_TYPE,
    CAST(HAS_PERMS_BY_NAME(
        QUOTENAME(T.TABLE_SCHEMA) + '.' + QUOTENAME(T.TABLE_NAME),
        'OBJECT',
        'SELECT'
    ) AS int) AS CanSelect
FROM INFORMATION_SCHEMA.TABLES T
ORDER BY T.TABLE_SCHEMA,T.TABLE_NAME;
"@
    $rows=@(Invoke-SqlRows $q)
    $readable=@($rows | Where-Object { [int]$_.CanSelect -eq 1 })
    $blocked=@($rows | Where-Object { [int]$_.CanSelect -ne 1 })
    Write-Host "Visible tables/views: $($rows.Count)" -ForegroundColor Green
    Write-Host "Readable with current SQL login: $($readable.Count)" -ForegroundColor Green
    Write-Host "Not readable with current SQL login: $($blocked.Count)" -ForegroundColor $(if($blocked.Count -eq 0){"Green"}else{"Yellow"})
    $rows | Format-Table -AutoSize
  }


  "migration-discovery" {
    $targets = @(
      "NitroSell_ProductNavigation",
      "nitrosell_productphotos",
      "NitroSell_WebCategory",
      "NitroSell_WebDepartment",
      "NitroSell_WebProductNavigation",
      "WebLinK_item",
      "WebLinK_itemdynamic",
      "WebLinK_nitrosellpicturedetails",
      "WebLinK_productimages",
      "WebLinK_productnavigation",
      "WebLinK_category",
      "Voucher",
      "VoucherEntry",
      "VoucherFormatNumber",
      "AccountReceivable",
      "AccountReceivableHistory",
      "ARHistoryMirror",
      "Transaction",
      "TransactionEntry",
      "PUBLIC_Transaction",
      "PUBLIC_TransactionEntry",
      "PurchaseOrder",
      "PurchaseOrderEntry",
      "PurchaseOrderEntryDetail"
    )

    foreach ($target in $targets) {
      Write-Host ""
      Write-Host ("=" * 88) -ForegroundColor DarkGray
      Write-Host "TABLE/VIEW: $target" -ForegroundColor Cyan

      $escaped = $target.Replace("'", "''")
      $meta = @(Invoke-SqlRows @"
SELECT
    T.TABLE_SCHEMA,
    T.TABLE_NAME,
    T.TABLE_TYPE,
    C.ORDINAL_POSITION,
    C.COLUMN_NAME,
    C.DATA_TYPE,
    C.CHARACTER_MAXIMUM_LENGTH,
    C.IS_NULLABLE
FROM INFORMATION_SCHEMA.TABLES T
LEFT JOIN INFORMATION_SCHEMA.COLUMNS C
  ON C.TABLE_SCHEMA=T.TABLE_SCHEMA AND C.TABLE_NAME=T.TABLE_NAME
WHERE T.TABLE_NAME='$escaped'
ORDER BY C.ORDINAL_POSITION;
"@)

      if ($meta.Count -eq 0) {
        Write-Host "Not present." -ForegroundColor Yellow
        continue
      }

      $meta | Format-Table -AutoSize

      $safe = Resolve-SafeTableName $target
      $count = @(Invoke-SqlRows "SELECT COUNT_BIG(*) AS RowCount FROM $safe;")
      Write-Host "Row count: $($count[0].RowCount)" -ForegroundColor Green

      Write-Host "Sample rows (TOP 5):" -ForegroundColor DarkCyan
      try {
        @(Invoke-SqlRows "SELECT TOP 5 * FROM $safe;") | Format-List
      } catch {
        Write-Host "Sample read failed: $($_.Exception.Message)" -ForegroundColor Yellow
      }
    }
  }


  "product-web-diagnostic" {
    $q = @"
SELECT TOP 100
    I.ID AS StoreItemID,
    I.HQID AS HQItemID,
    I.ItemLookupCode,
    I.Description,
    I.ExtendedDescription,
    I.Content,
    I.PictureName,
    LPAM.WebDescription AS LocalPAM_WebDescription,
    WRONGPAM.WebDescription AS HQPAM_ByStoreItemID,
    HPAM.WebDescription AS HQPAM_ByHQID
FROM Item I
LEFT JOIN dbo.nitroasl_pamtable LPAM
  ON LPAM.ItemID = I.ID
LEFT JOIN HQcorp.dbo.nitroasl_pamtable WRONGPAM
  ON WRONGPAM.ItemID = I.ID
LEFT JOIN HQcorp.dbo.nitroasl_pamtable HPAM
  ON HPAM.ItemID = I.HQID
WHERE I.ItemLookupCode IN (
    'GW48-111','WZK96383','DOW7201','TES1133TT','TES1162TT','BSI-117',
    'ULP81126','ULP81156','TES1103TT','TES1104TT','TES1108TT',
    'TES1110TT','TES1111TT','TES1112TT'
)
ORDER BY I.ItemLookupCode;
"@
    try {
      $rows = @(Invoke-SqlRows $q)
      Write-Host "Web-description diagnostic rows: $($rows.Count)" -ForegroundColor Green
      $rows | Format-List
    } catch {
      Write-Host "PAM web-description diagnostic failed; showing PAM schemas instead." -ForegroundColor Yellow
      foreach ($target in @("nitroasl_pamtable")) {
        Write-Host ""
        Write-Host "LOCAL SCHEMA: $target" -ForegroundColor Cyan
        $escaped = $target.Replace("'", "''")
        @(Invoke-SqlRows @"
SELECT ORDINAL_POSITION,COLUMN_NAME,DATA_TYPE,CHARACTER_MAXIMUM_LENGTH
FROM INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_NAME='$escaped'
ORDER BY ORDINAL_POSITION;
"@) | Format-Table -AutoSize
      }
      throw
    }
  }

  "database-relations" {
    $q = @"
SELECT
    fk.name AS ForeignKeyName,
    OBJECT_SCHEMA_NAME(fk.parent_object_id) AS ChildSchema,
    OBJECT_NAME(fk.parent_object_id) AS ChildTable,
    COL_NAME(fkc.parent_object_id,fkc.parent_column_id) AS ChildColumn,
    OBJECT_SCHEMA_NAME(fk.referenced_object_id) AS ParentSchema,
    OBJECT_NAME(fk.referenced_object_id) AS ParentTable,
    COL_NAME(fkc.referenced_object_id,fkc.referenced_column_id) AS ParentColumn
FROM sys.foreign_keys fk
JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id=fk.object_id
ORDER BY ChildSchema,ChildTable,ForeignKeyName,fkc.constraint_column_id;
"@
    $rows=@(Invoke-SqlRows $q)
    Write-Host "Foreign-key relationships found: $($rows.Count)" -ForegroundColor Green
    if ($rows.Count -eq 0) { Write-Host "No declared foreign keys were found. RMS may rely on implicit relationships." }
    else { $rows | Format-Table -AutoSize }
  }

  "table-count" {
    $safeTable=Resolve-SafeTableName $TableName
    $rows=Invoke-SqlRows "SELECT COUNT_BIG(*) AS RowCount FROM $safeTable;"
    Write-Host "Table: $TableName" -ForegroundColor Green
    $rows | Format-List
  }

  "table-preview" {
    if ($PreviewRows -lt 1) { $PreviewRows=25 }
    if ($PreviewRows -gt 100) { $PreviewRows=100 }
    $safeTable=Resolve-SafeTableName $TableName
    Write-Host "Previewing TOP $PreviewRows rows from $TableName" -ForegroundColor Green
    Invoke-SqlRows "SELECT TOP $PreviewRows * FROM $safeTable;" | Format-Table -AutoSize
  }

  "customers-export" {
    $exportDir = Split-Path -Parent $CustomerExportPath
    if (-not (Test-Path $exportDir)) {
      New-Item -ItemType Directory -Path $exportDir -Force | Out-Null
    }
    Write-Host "Reading RMS customers (read-only)..." -ForegroundColor Cyan
    $rows = @(Invoke-SqlRows $customerExportQuery)
    $ids = @($rows | ForEach-Object { [string]$_.RMSCustomerID })
    $unique = @($ids | Sort-Object -Unique).Count
    Write-Host "Customers read: $($rows.Count); unique RMS IDs: $unique" -ForegroundColor Green
    if ($unique -ne $rows.Count) { throw "Repeated RMS customer IDs; no file written." }
    $rows | Export-Csv -Path $CustomerExportPath -NoTypeInformation -Encoding UTF8
    $file = Get-Item $CustomerExportPath
    Write-Host "Wrote $($file.FullName) ($($file.Length) bytes)" -ForegroundColor Green
    Write-Host "Import it over the LS: importer Customers tab with 'Convert text to numbers, dates and formulas' turned OFF (keeps ZIP codes and IDs as typed)."
  }

  "product-export" {
    $exportDir = Split-Path -Parent $ProductExportPath
    if (-not (Test-Path $exportDir)) {
      New-Item -ItemType Directory -Path $exportDir -Force | Out-Null
    }

    Write-Host "Reading enriched RMS product catalog..." -ForegroundColor Cyan
    $rows = @(Invoke-SqlRows $productExportQuery)
    Write-Host "Products read: $($rows.Count)" -ForegroundColor Green

    $rows | Export-Csv -Path $ProductExportPath -NoTypeInformation -Encoding UTF8
    $file = Get-Item $ProductExportPath

    # Write a sidecar manifest so the migration notebook can prove that the
    # CSV came from a recent RMS read instead of silently reusing an old file.
    # The snapshot counts are read directly from RMS immediately after export.
    $snapshotRows = @(Invoke-SqlRows @"
SELECT
    (SELECT COUNT_BIG(*) FROM Item) AS ItemCount,
    (SELECT COUNT_BIG(*) FROM Supplier) AS SupplierCount,
    (SELECT COUNT_BIG(*) FROM Department) AS DepartmentCount,
    (SELECT COUNT_BIG(*) FROM Category) AS CategoryCount,
    (SELECT COUNT_BIG(*) FROM Alias) AS AliasCount,
    (SELECT COUNT_BIG(*) FROM SupplierList) AS SupplierListCount,
    (SELECT MAX(LastUpdated) FROM Item) AS MaxItemLastUpdated,
    (SELECT COUNT(DISTINCT NULLIF(LTRIM(RTRIM(SubDescription3)), '')) FROM Item) AS DistinctBrandCount;
"@)
    $snapshot = if ($snapshotRows.Count) { $snapshotRows[0] } else { $null }
    if ($null -eq $snapshot) {
      throw "Could not read RMS freshness snapshot after product export."
    }

    $manifestPath = "$ProductExportPath.manifest.json"
    $manifest = [ordered]@{
      schema_version = 1
      generated_at_utc = (Get-Date).ToUniversalTime().ToString("o")
      source_database = [string]$config.database
      csv_file = $file.Name
      csv_sha256 = (Get-FileHash -Path $ProductExportPath -Algorithm SHA256).Hash.ToLowerInvariant()
      export_row_count = [int64]$rows.Count
      rms_snapshot = [ordered]@{
        item_count = [int64]$snapshot.ItemCount
        supplier_count = [int64]$snapshot.SupplierCount
        department_count = [int64]$snapshot.DepartmentCount
        category_count = [int64]$snapshot.CategoryCount
        alias_count = [int64]$snapshot.AliasCount
        supplier_list_count = [int64]$snapshot.SupplierListCount
        distinct_brand_count = [int64]$snapshot.DistinctBrandCount
        max_item_last_updated = [string]$snapshot.MaxItemLastUpdated
      }
    }
    $manifest | ConvertTo-Json -Depth 6 | Set-Content -Path $manifestPath -Encoding UTF8

    Write-Host "Product export complete." -ForegroundColor Green
    Write-Host "Path: $($file.FullName)"
    Write-Host "Manifest: $manifestPath"
    Write-Host "SHA256: $($manifest.csv_sha256)"
    Write-Host "Size: $([math]::Round($file.Length / 1MB, 2)) MB"
    Write-Host "Brand source: Item.SubDescription3"
    Write-Host "UPC/aliases source: Alias"
    Write-Host "Supplier item code source: SupplierList.ReorderNumber"
    Write-Host "Supplier code source: Supplier.Code"
    Write-Host "Web description source: HQcorp.dbo.nitroasl_pamtable.WebDescription joined on Item.HQID"
  }

  "customers-preview" {
    $previewQuery = $customerQuery.Replace("SELECT`n    C.ID", "SELECT TOP 10`n    C.ID")
    Invoke-SqlRows $previewQuery | Format-Table -AutoSize
  }

  "snapshot" {
    $customers = @(Invoke-SqlRows $customerQuery)
    $transactions = @(Invoke-SqlRows $transactionQuery)
    Write-Host "Customers read: $($customers.Count)"
    Write-Host "91-day transactions read: $($transactions.Count)"
    $batchSize = if ($config.batchSize) { [int]$config.batchSize } else { 250 }

    for ($i = 0; $i -lt $customers.Count; $i += $batchSize) {
      $end = [Math]::Min($i + $batchSize - 1, $customers.Count - 1)
      $batch = @($customers[$i..$end])
      $result = Invoke-BridgePost @{ customers = $batch; transactions = @() }
      Write-Host "Customer batch $($i + 1)-$($end + 1): staged $($result.customers_staged)"
    }

    for ($i = 0; $i -lt $transactions.Count; $i += $batchSize) {
      $end = [Math]::Min($i + $batchSize - 1, $transactions.Count - 1)
      $batch = @($transactions[$i..$end])
      $result = Invoke-BridgePost @{ customers = @(); transactions = $batch }
      Write-Host "Transaction batch $($i + 1)-$($end + 1): staged $($result.transactions_staged), resolved $($result.transactions_resolved)"
    }
    Write-Host "Snapshot upload complete." -ForegroundColor Green
  }
}
