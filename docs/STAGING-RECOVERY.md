# Backup dan pemulihan staging

CLI host-admin `scripts/staging_backup.py` sekarang menangani backup, verifikasi dan SQL restore staging Docker. Format tetap arsip TagihNet AES-256-GCM versi1, maksimal1GiB. Database/password/keys development tidak dipakai. Operasi ini bukan endpoint web dan tidak menambah hak role runtime.

## Backup yang dapat diulang

Staging instance ini sudah mempunyai key privat `data/staging/secrets/backup-key.json`. Jangan membuat ulang atau menimpanya. Untuk lingkungan baru yang belum punya key, jalankan `keygen` dengan path tujuan baru, lalu simpan kunci terpisah dari arsip.

```bash
.venv/bin/python scripts/staging_backup.py keygen /private/backup-key-baru.json
```

Contoh backup pada instance yang ada:

```bash
.venv/bin/python scripts/staging_backup.py backup data/staging/backups/TagihNet-staging-20261115-managed.tnbk --directory data/staging --key-file data/staging/secrets/backup-key.json
.venv/bin/python scripts/staging_backup.py verify data/staging/backups/TagihNet-staging-20261115-managed.tnbk --key-file data/staging/secrets/backup-key.json
```

Arsip contoh itu sudah dibuat dan diverifikasi. Pengulangan perlu nama arsip baru; target lama, termasuk symlink yang sudah ada, tidak ditimpa. CLI tidak menghapus backup lama. Gunakan nama bertimestamp pada penjadwal host bila diperlukan; pemasangan cron/timer/offsite dan retensi belum diotomatisasi.

Identitas proyek, service database, image PG yang dipatok dan volume diperiksa sebelum pg_dump. Tools PG dari container yang sama berjalan sebagai UID999 dengan role migrator pemilik database, melalui Unix socket privat yang tidak dibagi ke aplikasi. Tidak ada password pada argv/output. pg_dump memakai snapshot konsisten saat sumber berjalan; semua stdout dialirkan ke enkripsi, diagnostik dipisahkan. Arsip baru dipublikasikan secara atomik hanya jika pg_dump selesai sukses. Tidak ada dump plaintext permanen saat backup.

## Uji restore backup terpantau

Jalankan lab PostgreSQL lokal dan pilih pasangan direktori `package_dir` dan `keys_dir` yang dilaporkan oleh [penyiapan paket backup terpantau](RECOVERY-HANDOFF.md#paket-untuk-backup-terpantau). Gunakan output baru di luar kedua direktori tersebut.

```bash
.venv/bin/python scripts/postgres_lab.py start
.venv/bin/python scripts/verify_monitored_restore.py --directory data/staging \
  --package-dir /path/paket --keys-dir /path/kunci \
  --output data/evidence/monitored-restore-baru.json
```

Verifier mengautentikasi salinan privat paket, mencocokkannya dengan backup berhasil yang terakhir dicatat, lalu memulihkan SQL ke database baru di lab loopback. Verifier membandingkan hash seluruh baris, urutan logis dan metadata kolom, serta `last_value` dan `is_called` seluruh sequence di skema `public`. Pembacaan sumber memakai transaksi hanya-baca. Jalankan saat sumber tenang karena penulisan bersamaan atau perubahan arsip terpantau menggagalkan perbandingan.

Database uji dibuang saat verifikasi selesai, termasuk jika restore atau perbandingan gagal. Laporan privat mencatat hasil kecocokan, jumlah rekaman MFA yang berhasil didekripsi jika ada, dan durasi operasi SQL restore. Uji ini mengukur pemulihan database di lab lokal. Untuk latihan pemulihan web, sesi dan worker, ikuti alur proyek baru di bawah ini.

## Restore ke proyek baru

Pilih direktori baru dan port loopback yang belum dipakai. **Jangan jalankan up/bootstrap pada target sebelum restore**, karena keduanya dapat membuat tabel/akun dan target yang sudah digunakan akan ditolak.

Pada host Docker `vfs`, ukur ruang sebelum menyiapkan proyek. Hasil estimasi dapat membantu menentukan apakah perlu memakai host dengan ruang tambahan. [Estimasi ruang pemulihan Docker](STAGING-OPERATIONS.md#estimasi-ruang-pemulihan-docker)

```bash
.venv/bin/python scripts/staging_lab.py prepare --directory data/staging-recovery-baru --port 20443
.venv/bin/python scripts/staging_backup.py restore data/staging/backups/TagihNet-staging-20261115-managed.tnbk --directory data/staging-recovery-baru --key-file data/staging/secrets/backup-key.json --mfa-key-file data/staging/secrets/mfa-key
.venv/bin/python scripts/staging_lab.py up --directory data/staging-recovery-baru
```

Restore mengautentikasi seluruh arsip dan memeriksa jenis/signature PG sebelum mengakses Docker/database atau mengganti kunci target. Target wajib manifest prepare baru, belum initialized/restore, dan belum mempunyai volume database. Error socket/izin tidak dianggap bukti volume hilang. Pengunci direktori dipakai bersama oleh restore/up/resume-workers agar operasi yang bersaing tidak mengaktifkan target saat pemulihan.

Hanya database target baru yang dimulai. Role restore harus pemilik database; catalog diperiksa kosong, kecuali public schema/default privileges bawaan provisioning. `pg_restore --single-transaction --exit-on-error --no-owner --no-acl` memakai role migrator dan tidak menjalankan --clean/--create. Tidak ada objek database lama yang dihapus. Archive/dump dari pemegang kunci dipercaya sebagai SQL host-admin, bukan sandbox SQL.

Kunci MFA asli dibaca dari file privat0400/0600 dan disalin hanya ke kunci target yang belum pernah dipakai. Cipher seluruh MFADevice yang dipulihkan diuji dengan kunci tersebut. Kunci sesi target tetap acak baru, sehingga cookie/sesi serta token bertanda tangan dari lingkungan lama tidak langsung berlaku. Password hash dan perangkat MFA dalam database tidak direset. File bootstrap-password yang baru dibuat target tidak mengganti sandi akun hasil restore; gunakan sandi akun dari backup, bukan bootstrap ulang.

Restore yang gagal/interupsi diberi status failed/preparing dan aplikasi/worker diblokir. Dump SQL invalid di-rollback. Jika SQL sudah berhasil tetapi kunci MFA salah, data dipertahankan pada target gagal yang tetap terisolasi; jangan menganggapnya kosong atau siap digunakan. Periksa hasil, gunakan target baru untuk percobaan berikutnya, dan tangani sisa resource hanya setelah memastikan kepemilikannya. Tidak ada cleanup otomatis pada target pengguna.

## Tinjau sebelum menyalakan worker

Restore sukses diberi `recovery_pending`. Up hanya membuka web; tiga worker tetap berhenti. Bandingkan jumlah/digest data, saldo, faktur, foto, konfigurasi dan hak akses. Rekonsiliasi transaksi/perubahan hak/recovery code yang mungkin terjadi setelah waktu snapshot, lalu tinjau jadwal/reminder/job yang masih antre. Sesi baru tidak menyelesaikan rollback counter MFA atau kejadian pascabackup; tidak ada jaminan anti-replay lintas rollback snapshot.

Sesudah rekonsiliasi, operator host dapat secara eksplisit menjalankan:

```bash
.venv/bin/python scripts/staging_lab.py resume-workers --directory data/staging-recovery-baru
```

Perintah ini memulai ketiga worker dan menghapus hold pada manifest. Up berikutnya mengikuti perilaku normal. Manifest dipublikasikan dengan rename atomik dan fsync. Restore/up/resume tidak boleh dipaksa dengan mengubah flag JSON atau menjalankan compose langsung untuk melewati hold.

Saat hold aktif, `resume-workers` memeriksa bahwa ketiga worker berjalan sebelum menyimpan pelepasan hold. Jika startup atau penyimpanan manifest gagal, perintah menghentikan worker proyek dan memeriksa kembali hold. Jika hasil penghentian belum bisa dipastikan, perintah melaporkan bahwa hold perlu diperiksa. Transaksi yang sudah terkomit tetap tercatat. Tinjau ledger dan antrean sebelum mencoba lagi.

Verifier staging menguji pelepasan hold pada clone fiktif setelah pemeriksaan snapshot dan akses selesai. Ia menyalakan satu worker lalu mensimulasikan kegagalan startup dan memeriksa bahwa proyek kembali ke hold dengan HTTPS sehat. Percobaan berikutnya memeriksa faktur dari batch, pengingat SLA simulasi, dan tiga job jaringan beserta upaya pemrosesan serta auditnya. Perintah resume diulang dan hasil yang diperiksa harus tetap cocok, termasuk ledger tagihan awal. Laporan `worker_resume` diterbitkan setelah cleanup. Durasi `service_verified_seconds` tetap berakhir pada pemeriksaan layanan saat worker masih tertahan.

## Bukti pengujian lokal

16 tes baru,471 total pada masing-masing backend. Kasus mencakup pg_dump sukses/gagal dan non-clobber, authenticasi sebelum Docker, tipe arsip, key/MFA file, identitas source/volume, error socket, pengunci bersama, failed-start dan explicit worker resume.17 skenario proses PG serta dump/restore generik lulus setelah jalur stream backup dibagi pakai.

`scripts/verify_staging_backup.py` menjalankan seluruh verifier HTTPS staging lalu menambah dua tenant, faktur249.750, pembayaran100.000 +25.000 yang direversal, saldo149.750, foto binary, MFA, batch jadwal dan reminder/network job antre. Sumber uji dihentikan penulisnya saat perbandingan supaya snapshot pembanding stabil. Backup/restore membandingkan setiap tabel aplikasi/auth/framework dan sequence last_value/is_called. Old cookie ditolak, password/TOTP/CSRF dan unduhan foto berizin bekerja; replay OTP yang diterima pada target ditolak. Kunci salah/tamper/source-target/target terpakai/MFA salah/dump invalid diuji. Seluruh stack sementara dibuang; data demo dan staging pengguna tetap.

Pada instance ini arsip awal `data/staging/TagihNet-staging-20261115.tnbk` yang sebelumnya hanya dibaca ulang kini juga dipulihkan ke `data/staging-recovery-20261115`, port19443. Semua payload aplikasi/auth cocok dengan staging sumber:1 ISP/owner,0 MFA/pelanggan/faktur. Web/database clone sehat; worker clone tetap ditahan dan tidak diaktifkan untuk tes. Source dan kunci/arsip lama dipertahankan.

CI staging kini menjalankan verifier gabungan; hasil remote belum dikonfirmasi. Ini bukan offsite/PITR/HA, uji kapasitas atau RPO/RTO produksi. Container/volume tidak dijamin ikut snapshot cloud; pertahankan archive, key, MFA key dan metadata di media yang dapat dipulihkan, dengan custody terpisah. Panduan runtime: [STAGING](STAGING.md).

Checkpoint operasi berikutnya menyediakan watcher lokal dan backup berkala opt-in; panduan [STAGING-OPERATIONS](STAGING-OPERATIONS.md). Ini tidak mengubah batas restore/recovery hold atau menambahkan offsite/systemd/retensi.

Checkpoint paket pemulihan menambah export/verify offline/restore dari salinan paket dan custody key terpisah. Verifier kini memulihkan ulang setelah sumber fiktif/volume/arsip/key asal dihapus, dengan full table/sequence/auth/photo checks dan worker hold. Source pengguna dipertahankan. Lihat [RECOVERY-HANDOFF](RECOVERY-HANDOFF.md); ini belum offsite/host terpisah.

## Pengukuran pemulihan layanan di staging

Pada host uji yang sudah memiliki image staging dan ruang Docker yang cukup, jalankan latihan dengan direktori sementara dan data fiktif.

```bash
.venv/bin/python scripts/verify_staging_backup.py --output data/evidence/staging-service-recovery-baru.json
```

Tiga durasi berikut dihitung dari titik yang sama, tepat sebelum target baru disiapkan. Pada saat itu, sumber uji sudah dihapus dan salinan paket serta kunci sudah tersedia. Pengukuran memakai jam monotonik.

| Kolom | Titik akhir |
| --- | --- |
| `database_restored_seconds` | Target disiapkan, paket diautentikasi, SQL dipulihkan, dan kunci MFA diperiksa |
| `https_ready_seconds` | Tabel dan sequence cocok dengan sumber, lalu health check HTTPS lulus dengan CA target |
| `service_verified_seconds` | Login MFA, akses aplikasi, data bisnis, foto, dan penahanan worker sudah diperiksa |

Laporan privat terbit setelah pemeriksaan tambahan dan cleanup lulus. Job staging pada workflow `Verify TagihNet` menerbitkan ringkasan agregat. Untuk RTO produksi, ukur sejak insiden di target nyata hingga layanan kembali tersedia, termasuk pengambilan backup offsite, penyediaan image dan infrastruktur, dan pengalihan trafik. [Workflow verifikasi](https://github.com/yopihermawan/TagihNet/actions/workflows/tests.yml)

## Latihan rekonsiliasi pembayaran pascabackup

Latihan PostgreSQL mencatat pembayaran dan reversal fiktif pada sumber sementara setelah backup dan bukti pembanding tersedia. Verifier mengambil jumlah perubahan dari ledger sumber, menghapus database sumber uji, lalu memulihkan salinan penerima dan mengecek kesesuaian dengan bukti snapshot. Laporan `post_backup_billing` menunjukkan jumlah pembayaran dan reversal yang perlu direkonsiliasi serta selisih saldo.

Pada database lab baru yang dipulihkan dari paket yang sama, latihan menerapkan transaksi fiktif dengan referensi kejadian asli melalui fungsi pencatatan pembayaran dan reversal. Laporan `post_backup_replay` mencatat saldo hasil rekonsiliasi dan jumlah penambahan pada ledger, audit, dan antrean. Penerapan kedua harus mempertahankan hash seluruh tabel dan sequence hasil penerapan pertama. Seluruh database latihan dibersihkan sesudah pengujian.

```bash
.venv/bin/python scripts/postgres_lab.py run scripts/verify_network_recovery_migration.py --output data/evidence/rekonsiliasi-pascabackup-baru.json
```

Pada pemulihan operasional, cocokkan transaksi sejak snapshot dengan catatan eksternal yang berwenang. Gunakan identitas ISP, faktur, dan referensi kejadian untuk memeriksa duplikasi. Cocokkan setiap reversal dengan pembayaran asal, rekonsiliasi saldo dan antrean, lalu tinjau hasilnya sebelum melepas hold worker. Penetapan RPO produksi memerlukan pembandingan dengan penulisan terakhir yang dapat dibuktikan pada target dan sumber catatan independen.
