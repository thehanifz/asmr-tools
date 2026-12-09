// PM2 — ASMR Tools di CasaOS (pengganti unit systemd asmr-tools-casaos)
// Start : pm2 start ecosystem.config.js
// Reboot: pm2 save && pm2 startup   (sekali saja, agar otomatis naik lagi)
module.exports = {
  apps: [
    {
      name: "asmr-tools",
      cwd: "/mnt/nvme/asmr-tools",
      script: "/mnt/nvme/asmr-tools/venv/bin/python",
      args: "-m uvicorn server:app --host 127.0.0.1 --port 18320",
      interpreter: "none",
      autorestart: true,
      restart_delay: 5000,
      watch: false,
      time: true,
      out_file: "/mnt/nvme/asmr-tools/logs/pm2-out.log",
      error_file: "/mnt/nvme/asmr-tools/logs/pm2-error.log",
    },
  ],
};
