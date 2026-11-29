# Paket pemulihan portabel

Checkpoint 15 November 2026 WIB. `scripts/recovery_package.py` menyiapkan salinan pemulihan yang dapat dibaca tanpa direktori staging asli. Ini CLI administrator host, mencakup seluruh database/ISP. Gunakan dari root checkout dengan interpreter `.venv/bin/python`. Panduan SQL restore dan rekonsiliasi tetap [STAGING-RECOVERY](STAGING-RECOVERY.md).

## Membuat salinan

Input adalah arsip PostgreSQL custom terenkripsi yang sudah selesai, kunci backup asli, dan kunci enkripsi MFA asli. Ketiganya diperiksa sebelum direktori hasil dibuat. Contoh memakai arsip staging yang sudah ada:

```bash
.venv/bin/python scripts/recovery_package.py export --archive data/staging/backups/TagihNet-staging-20261115-managed.tnbk --archive-key-file data/staging/secrets/backup-key.json --mfa-key-file data/staging/secrets/mfa-key --package-dir data/recovery-handoff/archives/staging-20261115 --keys-dir data/recovery-handoff/keys/staging-20261115
.venv/bin/python scripts/recovery_package.py verify --package-dir data/recovery-handoff/archives/staging-20261115 --keys-dir data/recovery-handoff/keys/staging-20261115
```

Nama tujuan pada contoh dipakai satu kali. Untuk salinan berikutnya pilih dua nama baru. Folder yang sudah ada, symlink, atau folder yang bersarang satu sama lain ditolak. Input tidak ditimpa/dihapus. Arsip yang disalin diautentikasi lagi; manifest diterbitkan terakhir secara atomic/no-clobber. Export terputus dapat menyisakan direktori privat parsial; verify menolaknya, dan retry memakai nama baru. Tidak ada penghapusan otomatis file pengguna.

| Direktori | Isi tepat |
| --- | --- |
| Paket | `archive.tnbk`, `manifest.json` |
| Custody kunci terpisah | `backup-key.json`, `mfa.key` |

Direktori hasil dan parent baru0700, file0600. Pembacaan menerima file reguler privat0400/0600; root folder wajib privat dan bukan symlink. File tambahan/kurang ditolak. Manifest tidak merekam path asli, password DB, session key atau kredensial pengguna. Penyalinan memakai kunci yang sama; ini bukan rotasi key. Package dan folder key tetap dipertahankan bersama pasangan yang benar, dengan akses dan retensi masing-masing.

Dua direktori contoh berada pada **satu mesin/workspace**. Keduanya belum menjadi media/offsite independen. Untuk penerapan nyata, pindahkan paket dan custody kunci melalui media/akses terpisah yang disetujui organisasi, pertahankan permission, lalu jalankan verify di tujuan. Alat ini tidak mengunggah, mengonfigurasi layanan cloud storage atau mengirim kunci keluar.

## Verifikasi dan format

Manifest v1 berisi ID paket, waktu UTC, HEAD Git exporter, ukuran/SHA-256 arsip, SHA-256 kunci MFA dan HMAC. HMAC-SHA256 memakai key turunan HKDF-SHA256 dari key backup, salt ID paket16byte dan info `TagihNet/recovery-handoff/manifest/v1`. Data HMAC adalah JSON canonical ASCII dengan key terurut/separator ringkas, tanpa field mac. Pembandingan memakai compare_digest. Ini autentikasi oleh pemegang key, bukan tanda tangan identitas pihak ketiga.

Manifest diautentikasi sebelum mempercayai hash/metadata. Hash arsip/pasangan MFA lalu diperiksa, disusul autentikasi **seluruh** AES-GCM dan jenis/signature PGDMP. SHA/HMAC manifest tidak menggantikan GCM. Metadata plain dapat dibaca, tetapi tidak mengandung material key; fingerprint MFA mengikat key yang diberikan saat export, termasuk bila backup tidak memuat perangkat MFA. Kecocokan key dengan cipher perangkat dalam database tetap diperiksa oleh helper SQL setelah restore; export tidak membuktikan bahwa operator memilih key historis yang tepat. Format arsip TNBK AES-GCM v1/batas1GiB tidak berubah. Metadata manifest maksimal16KiB, field/tipe/duplikat/versi/digest divalidasi; tidak ada ekstraksi tar/zip atau path dari manifest yang dieksekusi.

`exporter_commit` mencatat HEAD checkout saat export, bukan bukti commit pembuat dump, status working tree bersih atau kompatibilitas schema. Catat image/revision aplikasi dan migrasi saat backup secara operasional; tinjau kode/schema target sebelum up. File dump tetap input SQL tepercaya dari pemegang key. Paket tidak memuat image Docker/dependency, domain/TLS credential, password DB atau konfigurasi server asli.

`verify` bekerja offline tanpa Docker/database/sumber staging. Kunci salah, metadata diubah, arsip ditukar, kunci MFA tertukar, atau paket tidak lengkap menghasilkan exit1. CLI hanya mencetak hasil/jenis error generik, tanpa body exception/faktor. Tidak ada proses web/worker yang dimulai oleh verify.

## Paket untuk backup terpantau

Jalankan dari host staging utama setelah backup berhasil. Siapkan dua direktori induk privat yang terpisah untuk paket dan kunci.

```bash
.venv/bin/python scripts/staging_backup_custody.py --directory data/staging --package-root data/recovery-handoff/archives --keys-root data/recovery-handoff/keys
```

Perintah memeriksa backup aktif berdasarkan konfigurasi watcher, waktu arsip terautentikasi dan kunci MFA staging. Hasil `reused` memakai pasangan terverifikasi yang sudah cocok. Hasil `created` berarti paket dan kunci diterbitkan dengan nama baru. Gunakan nilai `package_dir` dan `keys_dir` dari JSON sebagai argumen pemeriksaan rilis staging.

Lock lokal membatasi penyiapan paket ke satu proses per staging. Jika proses lain memegang lock, panggilan dapat diulang setelah proses itu selesai. Watcher dapat membuat backup saat penyalinan berlangsung. Jika backup aktif berganti di tengah proses, perintah memberi kegagalan agar pemeriksaan berikutnya memilih arsip terbaru. Ekspor parsial tetap berada di nama lamanya dan dapat diperiksa melalui inventaris. Pasangan yang dihasilkan merupakan salinan pemulihan lokal. [Prosedur pemeriksaan rilis](RELEASE-RUNBOOK.md)

## Inventaris backup staging

Jalankan dari host staging untuk memeriksa arsip `.tnbk` pada direktori backup yang dikonfigurasi. Opsional, berikan dua direktori induk berisi pasangan paket dan custody dengan nama folder anak yang sama.

```bash
.venv/bin/python scripts/staging_backup_inventory.py --directory data/staging --package-root data/recovery-handoff/archives --keys-root data/recovery-handoff/keys --output data/evidence/backup-inventory-baru.json
```

Inventaris mengautentikasi isi AES-GCM dan memeriksa penanda dump PostgreSQL `PGDMP`. Tanggal dan umur backup diambil dari header yang sudah diautentikasi. Autentikasi dan penghitungan hash membaca deskriptor arsip yang sama. Laporan memuat ukuran logis per nama file, hasil verifikasi, dan paket dengan ciphertext serta kunci MFA yang sesuai. Paket historis dengan kunci MFA berbeda masih dapat terverifikasi sebagai pasangan untuk arsip historisnya.

Pilih output baru di luar direktori arsip dan custody. Laporan diterbitkan sebagai file privat `0600`. Exit 0 berarti verifikasi lulus. Exit 1 menandai masalah seperti arsip rusak, pasangan parsial, backup terpantau di luar daftar, paket yang tidak cocok, atau perubahan metadata saat diperiksa. Saat dua direktori custody diberikan, backup terpantau harus memiliki paket yang cocok. Cadangan historis ditampilkan bersama status dan pasangan yang ditemukan. Ukuran logis membantu perencanaan retensi, sedangkan uji pemulihan database tetap mengikuti prosedur restore pada target terpisah.

### Simulasi retensi backup

Tambahkan umur dalam hari dan jumlah arsip terbaru yang ingin dipertahankan. Contoh ini memakai tujuh hari dan tiga arsip terbaru untuk peninjauan.

```bash
.venv/bin/python scripts/staging_backup_inventory.py --directory data/staging --package-root data/recovery-handoff/archives --keys-root data/recovery-handoff/keys --retain-days 7 --keep-latest 3 --output data/evidence/backup-retention-baru.json
```

Arsip yang ditunjuk watcher, arsip terbaru sesuai jumlah pilihan, dan arsip yang masih dalam jendela umur masuk kategori `retain`. Umur dihitung dari timestamp yang diautentikasi. Arsip lebih tua dengan paket kustodi lokal yang cocok masuk `review`. Arsip lebih tua tanpa pasangan cocok masuk `needs_verified_copy`. Inventaris bermasalah atau berubah saat dibaca menghasilkan rencana `blocked`.

Perintah menghasilkan laporan baca-saja dengan jumlah dan ukuran logis per kategori. Untuk keputusan retensi produksi, gunakan inventaris yang baru dan konfirmasi salinan pada media offsite serta aturan retensi organisasi.

Ringkasan `custody_coverage` menghitung cakupan berdasarkan jumlah arsip, untuk seluruh inventaris (`all`) dan arsip yang dipertahankan (`retained`). `matched` menandai pasangan lokal terverifikasi dengan ciphertext dan fingerprint kunci MFA sumber yang cocok. `missing` berarti pemeriksaan selesai tanpa pasangan yang cocok. `unknown` berarti pemeriksaan kustodi dilewati atau inventaris diblokir. Gunakan `retained.missing` untuk menemukan kekurangan salinan pada arsip yang masih dipertahankan.

## Bukti pemulihan untuk penerima

Pada staging sumber, buat paket untuk backup terpantau lalu terbitkan bukti saat hasil restore lab cocok dengan staging.

```bash
.venv/bin/python scripts/verify_monitored_restore.py --directory data/staging --package-dir "$PACKAGE_DIR" --keys-dir "$KEYS_DIR" --receipt-output "$RECEIPT_FILE" --output data/evidence/restore-sumber-baru.json
```

Bukti privat `0600` memuat ID paket, hash arsip, hash gabungan isi tabel, kolom, dan sequence, jumlah agregat, serta HMAC yang diturunkan dari kunci backup dengan konteks khusus bukti. Simpan bukti sebagai file tersendiri di luar struktur paket dan kustodi. Penerima memakai salinan ketiganya dan lab PostgreSQL loopback yang sudah aktif. Gunakan versi PostgreSQL yang sesuai dengan latihan sumber.

```bash
.venv/bin/python scripts/verify_received_restore.py --package-dir "$RECEIVED_PACKAGE_DIR" --keys-dir "$RECEIVED_KEYS_DIR" --receipt "$RECEIVED_RECEIPT_FILE" --output data/evidence/restore-penerima-baru.json
```

Verifier memeriksa HMAC dan kecocokan paket sebelum restore. Database lab baru harus cocok dengan bukti, termasuk dekripsi record MFA yang tersedia. Setelah pemeriksaan, database uji dibersihkan. Keberhasilan membuktikan verifikasi dari berkas penerima dengan PostgreSQL lab. Penerapan offsite memerlukan media dan akses kustodi independen yang disetujui organisasi.

### Mengukur usia backup dan durasi pemulihan lab

Laporan penerima mencatat `restore_seconds` untuk impor SQL dan `timing.lab_drill_seconds` untuk durasi sejak pemeriksaan paket dimulai hingga rekonsiliasi selesai dan database uji dibersihkan. Durasi laboratorium memakai jam monotonik pada host dengan PostgreSQL lab yang sudah aktif dan berkas penerima sudah tersedia.

`timing.backup_age_seconds` menghitung selisih `timing.started_at` dan `timing.archive_created_at` pada UTC. Waktu pembuatan berasal dari header arsip yang terautentikasi, termasuk saat paket diekspor lama setelah backup dibuat. Jika selisihnya negatif, periksa sinkronisasi jam sumber dan penerima. Penetapan RPO produksi perlu pembandingan titik pemulihan terhadap penulisan terakhir. Penetapan RTO produksi perlu mengukur sejak gangguan hingga layanan target berfungsi kembali, termasuk akses offsite, penyediaan infrastruktur, dan pengalihan trafik.

### Uji restore arsip historis

Untuk arsip lama tanpa bukti pembanding sumber, uji paket dan kunci di lab PostgreSQL loopback terpisah. Buat salinan uji dari arsip dan kunci historis yang tersedia dengan prosedur [membuat salinan](#membuat-salinan).

```bash
.venv/bin/python scripts/verify_received_restore.py --package-dir "$HISTORICAL_PACKAGE_DIR" --keys-dir "$HISTORICAL_KEYS_DIR" --drill-only --output data/evidence/restore-historis-baru.json
```

Hasil `historical_postgresql_restore` mencatat jumlah tabel, baris, sequence, dan record MFA dari restore. Kunci MFA diuji terhadap setiap record yang tersedia. Nilai `mfa_records` nol berarti arsip tidak memuat ciphertext MFA untuk diuji. Database uji dibersihkan sebelum laporan terbit. Mode `--receipt` tetap digunakan untuk membandingkan hasil dengan bukti sumber. Setelah uji historis lulus, verifikasi kecocokan ciphertext dan kunci pada pasangan lokal yang disimpan, lalu perbarui inventaris.

## Memulihkan pada target baru

Siapkan kode/dependency/image yang sesuai, direktori baru dan port loopback kosong. Baca panduan recovery sebelum tindakan berikut:

```bash
.venv/bin/python scripts/staging_lab.py prepare --directory data/recovered-from-handoff-baru --port 20443
.venv/bin/python scripts/recovery_package.py restore --package-dir data/recovery-handoff/archives/staging-20261115 --keys-dir data/recovery-handoff/keys/staging-20261115 --target-dir data/recovered-from-handoff-baru
.venv/bin/python scripts/staging_lab.py up --directory data/recovered-from-handoff-baru
```

Restore membekukan salinan arsip terenkripsi dan key MFA terverifikasi ke temporary directory privat sebelum operasi target. Perubahan file input sesudah verifikasi tidak mengganti isi yang dikirim ke helper SQL. Salinan sementara dibersihkan pada penyelesaian normal; perlu ruang untuk ciphertext sementara dan payload SQL plaintext privat dari helper restore. Crash/SIGKILL bukan jaminan cleanup/secure erase.

Helper lama tetap memverifikasi GCM penuh sebelum Docker, identitas/volume/proyek/owner, target kosong dan shared lock; menjalankan pg_restore single transaction/no-clean. Key sesi target tetap baru, MFA memakai key asli, restore preparing/failed diblokir, dan recovery_pending menahan worker. Up membuka web untuk validasi. Tidak ada bootstrap/reset akun, auto-cutover atau resume worker dari paket ini. Password akun berasal dari snapshot; password bootstrap baru target tidak menggantikan sandi akun yang dipulihkan.

Tinjau akses/MFA, saldo/transaksi setelah snapshot, foto dan antrean/jadwal sebelum keputusan rekonsiliasi/resume yang eksplisit. Snapshot lama dapat mengembalikan consent/revocation/counter lama; paket tidak membuktikan anti-replay lintas rollback atau merekonstruksi transaksi pascasnapshot.

## Latihan terisolasi

```bash
.venv/bin/python scripts/verify_staging_backup.py
```

Verifier gabungan membuat sumber fiktif dengan dua tenant, ledger/pembayaran/reversal, MFA, foto binary, jadwal/batch dan outbox. Setelah seluruh recovery lama lulus, ia membuat paket+custody, menyalinnya ke direktori penerima, menguji key MFA salah, lalu menghapus **hanya sumber/volume/arsip/key sementara yang dibuat oleh latihan itu**. Paket ekspor awal juga dihapus; pemulihan hanya membaca salinan penerima.

Target baru harus cocok seluruh tabel aplikasi/auth/framework dan sequence sebelum up. HTTPS/password/TOTP/CSRF, penolakan sesi lama, unduhan foto/checksum, saldo149.750, replay OTP dalam target dan worker hold diperiksa lagi. Staging utama/default demo/clone yang dipertahankan tidak dihapus atau dienroll MFA untuk latihan. CI staging memakai verifier ini; hasil remote harus diperiksa terpisah.

Latihan ini masih pada Docker host yang sama. Pemulihan server/region terpisah, vault/custody independen, retensi, PITR/failover, RPO/RTO, beban dan audit produksi tetap belum dibuktikan. Tidak ada perubahan model atau dependensi pada checkpoint ini.


## Paket operasional lokal — 19 November 2026 WIB

Paket terbaru source adalah `data/recovery-handoff/archives/local-operations-20261119`
dengan custody terpisah `data/recovery-handoff/keys/local-operations-20261119`.
Arsip berasal dari backup aktual pascamigrasi0014 memakai kunci lama; autentikasi
arsip/manifest/MFA dan gate source aktif telah lulus. Pasangan lama tetap disimpan.
Clone held tetap memakai pasangan historis `staging-20261115` untuk gate recovery,
tanpa resume worker atau reset sandi arsip.

Latihan gabungan terbaru menyertakan18 tabel bisnis berisi data fiktif: dana/arus
kas/koreksi/tutup buku, gaji/payroll dibayar/slip, prospek/komisi/kampanye,
voucher terenkripsi/aktivasi dan topologi/port. Semua tabel/sequence serta
pemulihan setelah sumber fixture hilang lulus. Kunci MFA asli kini juga diperlukan
untuk dekripsi kata sandi voucher lewat HKDF terpisah; kunci backup tidak
menggantikan kunci tersebut. Data staging pengguna sendiri tidak diisi fixture.
Paket masih lokal satu workspace; offsite/vault/retensi/PITR/RPO/RTO belum dibuktikan.
