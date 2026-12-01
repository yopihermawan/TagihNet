# Status rilis TagihNet

Pada 29 November 2026 WIB, **staging lokal simulasi** menjalankan image dari commit `c56d386`. Preflight, HTTPS, dan pemeriksaan PostgreSQL lulus pada skema `0018_network_recovery`. Digest aplikasi aktif adalah `a905ae1b8b6fa57111f4cfb7fbed4ff3704f672f039623460d04519fd047e553`. Clone pemulihan sehat dengan worker tertahan. Watcher melaporkan 1.121 MiB tersedia dengan ambang 1.536 MiB. [Bukti pembaruan staging](TEST-REPORT.md#penerapan-rilis-pemeriksaan-runtime-di-staging)

## Hasil pengujian penerimaan

Nomor kriteria mengikuti brief awal. Istilah **Simulasi** menunjukkan alur yang benar-benar dijalankan dengan input fiktif di lingkungan lokal. [Brief awal](PRODUCT-BRIEF.md#8-pengujian-penerimaan)

| Kriteria | Hasil saat rilis lokal | Bukti |
| --- | --- | --- |
| 1. Login, logout, reset, timeout, dan pencabutan akses | Lulus lokal | Suite backend, login TOTP, browser keamanan dan ubah sandi |
| 2. Penolakan akses langsung | Lulus lokal | Tes izin endpoint, CSRF, aksi per peran, dan sesi dicabut |
| 3. Batas data dua ISP/pelanggan | Lulus untuk permukaan yang tersedia | HTTP, pencarian, PDF, ekspor, unggah privat, job. Kanal realtime belum tersedia |
| 4. Pencarian, filter, sorting, pagination, dan URL | Lulus lokal | Suite backend, workspace pelanggan, alur buka kembali daftar |
| 5. Simpan data pelanggan dan baca setelah reload | Lulus lokal | Browser pelanggan → faktur dan regresi backend |
| 6. Faktur unik setelah retry atau penerbitan bersamaan | Lulus lokal | PostgreSQL dua proses, overlap massal dan satuan, scheduler |
| 7. Rupiah, diskon, pajak, pembulatan, prorata, akhir bulan | Lulus lokal | Suite billing dan PSB, pratinjau tanggal, PDF |
| 8. Validasi autentikasi, nominal, mata uang, dan order webhook | Tertahan | Memerlukan gateway dan kontrak sandbox yang dipilih |
| 9. Callback sah yang diulang, bersamaan, atau terlambat | Tertahan | Replay ledger manual lulus. Kontrak callback menunggu gateway sandbox |
| 10. Pembayaran bersamaan dengan isolir | Lulus simulasi | PostgreSQL dua proses memeriksa ledger dan rekonsiliasi layanan |
| 11. Router gagal, riwayat pembayaran tetap benar | Lulus simulasi | Worker dan browser menguji kegagalan router, perbaikan skenario, dan retry |
| 12. Markup aman pada web dan dokumen | Lulus lokal | Encoding template, footer teks biasa, PDF tanpa tautan luar |
| 13. Validasi upload, impor, dan ekspor | Lulus lokal | Foto privat, CSV preview, scope tenant, batas ukuran, formula safe |
| 14. Aksi demo dibatasi pada simulasi | Lulus simulasi | Profil staging fail-closed, worker sintetis, dan guard server |
| 15. Metrik dashboard memiliki sumber dan penanda data lama | Lulus simulasi | Fixtures dashboard billing dan snapshot monitoring |
| 16. Tampilan desktop/mobile, keyboard, dan kondisi gagal | Lulus pada alur yang diuji | 129 pemindaian axe, 26 pemeriksaan keyboard, delapan skenario pohon aksesibilitas dan pemeriksaan ucapan Orca. Dialog lulus pembesaran Chromium 400%. Mode warna paksa dan fallback koordinat saat peta 503 lulus simulasi browser. [Catatan aksesibilitas](UX-AUDIT.md#aksesibilitas-dan-pemeriksaan-responsif) |
| 17. PDF A4 multipage, isi dan batas izin | Lulus lokal | Faktur panjang, kuitansi/reversal, readback nominal, dan tes lintas tenant |
| 18. Restore terenkripsi ke target kosong | Lulus lokal | SQLite dengan login MFA ulang, PostgreSQL dengan rekonsiliasi tabel, dan pemeriksaan paket clone staging |

## Bukti yang dijalankan ulang

- PostgreSQL lulus 938 tes. SQLite lulus 937 tes dengan satu tes penguncian PostgreSQL dilewati. Pada pengujian 22 November, lab PostgreSQL juga lulus 17 skenario lintas proses dan dua latihan pemulihan pada database terpisah. [Laporan pengujian](TEST-REPORT.md)
- Sepuluh alur Chromium memakai akun fiktif. Alur utama mencakup login TOTP, pelanggan, faktur, pembayaran simulasi, reversal, dan logout. `collectstatic`, faktur multipage dan kuitansi A4 lulus.
- Metadata PyPI untuk 16 versi runtime terkunci berhasil diperiksa. Tidak ada advisory aktif yang tercantum pada saat pemeriksaan. [Cakupan audit keamanan](SECURITY-AUDIT.md)
- Pemeriksaan 347 file teks terlacak pada snapshot aplikasi mencakup format kunci privat PEM dan pola token GitHub, AWS, serta Slack. Hasilnya nol kecocokan pada pola yang diperiksa.
- Laporan dan log privat tersedia di `data/evidence/local-release-20261122/`. Gunakan perintah pada runbook untuk membuat laporan baru ketika kode, image, atau backup berganti. [Runbook rilis staging](RELEASE-RUNBOOK.md)
- Pengujian portal Compose pada runner GitHub memverifikasi filter periode, paginasi, kuitansi reversal, dan isolasi akun. Seluruh 1.945 permintaan berhasil. P95 endpoint terburuk mencapai 285,42 ms pada 8 klien. Isi ledger cocok dan proyek uji dibersihkan. [Uji beban portal](STAGING-LOAD.md#hasil-portal-pada-runner-github)

## Prasyarat rilis produksi

| Bagian | Dependensi yang perlu tersedia | Bukti penutupan |
| --- | --- | --- |
| Infrastruktur | Server staging/produksi dan domain, sertifikat TLS publik, PostgreSQL privat dan penyimpanan secret | Pemeriksaan konfigurasi offline, PostgreSQL baca-saja, dan HTTPS tersedia. Verifikasi target mencakup isolasi jaringan, migrasi dan cutover yang direkonsiliasi |
| Pembayaran | Penyedia gateway, akun sandbox, identitas merchant dan webhook sesuai dokumentasi resmi | Tanda tangan, order dan nominal benar, replay dan kejadian tidak berurutan aman, ledger serta aktivasi cocok |
| Jaringan | Lab MikroTik/RADIUS yang diizinkan, akses privat dan akun dengan hak minimum | Sesi sebelum/sesudah isolir dan aktivasi, polling, IPv4/IPv6 laboratorium dan rekonsiliasi antrean |
| Pengiriman | Penyedia SMTP dan kanal pemberitahuan yang dipilih | Reset lewat STARTTLS loopback lulus. Verifikasi penyedia memerlukan akun sandbox, domain pengirim, dan pengujian kanal nyata |
| Operasi | Penyimpanan backup terpisah, aturan retensi, pemantauan dari host lain, dan anggaran kapasitas | Seluruh 22 arsip dalam inventaris 30 November memiliki pasangan lokal yang cocok. Backup terpantau terbaru lulus verifikasi dari salinan penerima. Verifikasi media offsite, pemulihan layanan, beban, failover, dan audit independen memakai target produksi |

[Pemeriksaan konfigurasi target produksi](RELEASE-RUNBOOK.md#pemeriksaan-konfigurasi-target-produksi)

Pemulihan Compose dari backup terpantau 23 November mencocokkan 62 tabel, 327 baris, metadata kolom, dan 57 sequence. Setelah image kandidat diterapkan pada staging utama, ruang Docker yang tersedia sekitar 1,85 GiB dan estimasi pemulihan 0,90 GiB. Matriks fitur mencatat pengembangan tersisa, termasuk siklus penagihan fleksibel, cakupan wilayah, dan portal lanjutan. [Prosedur estimasi ruang](STAGING-OPERATIONS.md#estimasi-ruang-pemulihan-docker) · [Matriks fitur](FEATURE-MATRIX.md)

Backup terpantau 29 November pukul 17.51 WIB lulus pemulihan ulang pada lab PostgreSQL. Isi 62 tabel, 327 baris, metadata kolom, dan 57 sequence cocok dengan staging sumber. Bukti privat tersedia di `data/evidence/staging-runtime-rollout-20261129.json`.

Pemeriksaan baca-saja untuk ID image staging aktif memperkirakan sekitar 1.732 MiB untuk image uji beban Compose, dengan sekitar 1.121 MiB tersedia pada Docker VFS. Selisih perkiraan sekitar 611 MiB sebelum ruang untuk volume database dan overhead. [Pemeriksaan kapasitas uji beban](STAGING-LOAD.md#periksa-kapasitas-sebelum-uji)

Uji beban Compose pada runner GitHub lulus pada 28 November 2026 WIB. Seluruh 1.120 permintaan berhasil, p95 endpoint terburuk mencapai 690,01 ms pada 8 klien, dan proyek pengujian dibersihkan. Pengukuran kapasitas produksi tetap memakai infrastruktur dan integrasi target. [Hasil uji beban](STAGING-LOAD.md#uji-beban-compose-di-runner-github)

Latihan rollback dengan skema yang sama lulus pada runner GitHub pada 29 November 2026 WIB. Kegagalan startup terdeteksi, kandidat normal dipulihkan, sesi dan data target cocok, dan proyek sementara dibersihkan. [Hasil latihan rollback](STAGING-ROLLOUT.md#hasil-di-runner-github)

Latihan migrasi PostgreSQL `0017` ke `0018` lulus di lab lokal dan GitHub Actions. Pemeriksaan mencocokkan 61 tabel, 345 baris, dan 56 sequence lama sesuai perubahan metadata yang diharapkan. Backup sebelum migrasi berhasil dipulihkan kembali ke skema `0017`. [Hasil latihan migrasi](TEST-REPORT.md#latihan-migrasi-postgresql-0017-ke-0018)

Backup berkala 30 November pukul 17.51 WIB lulus perbandingan dengan sumber dan verifikasi dari salinan penerima pada 62 tabel, 327 baris, serta 57 sequence. Pemeriksaan pemulihan mencatat sekitar 1.114 MiB ruang Docker tersedia. Peringatan kapasitas masih aktif dengan ambang 1.536 MiB, dan estimasi image uji beban Compose penuh mencapai 1.732 MiB. [Bukti backup berkala](TEST-REPORT.md#pemulihan-backup-berkala-30-november)
