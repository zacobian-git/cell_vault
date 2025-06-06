# Cell Vault

Cell Vault is a modern web application for managing cell line inventories, storage, and laboratory workflows. Built for research labs and biotech teams, it streamlines cell line tracking, storage mapping, documentation, and analytics—all in one secure platform.

## 🚀 Key Features

- **Cell Line Registry**: Store detailed metadata (name, species, passage, genetic mods, contamination status).
- **Storage Mapping**: Visualize and manage freezers, racks, boxes, and vial positions.
- **Batch & Inventory**: Track batch numbers, vial counts, passage history, and usage logs.
- **Check-in/Check-out**: Log vial movements and maintain a complete audit trail.
- **Document Management**: Upload certificates, test reports, and SOPs.
- **User Roles & Workspaces**: Admin, Researcher, Technician roles with workspace isolation.
- **Analytics Dashboard**: Usage stats, stock trends, and contamination incident rates.
- **Alerts & Reminders**: Notifications for low stock, expiring samples, and due tests.

## 🛠️ Installation

1. **Clone the repository:**
   ```powershell
   git clone https://github.com/yourusername/cell_vault.git
   cd cell_vault
   ```
2. **Create and activate a virtual environment:**
   ```powershell
   python -m venv venv
   .\venv\Scripts\activate
   ```
3. **Install dependencies:**
   ```powershell
   pip install -r requirements.txt
   ```
4. **Initialize the database and run the app:**
   ```powershell
   python app.py
   ```
5. **Open in your browser:**
   Visit [http://127.0.0.1:5000](http://127.0.0.1:5000)

## 📖 Usage

- Register an account and log in.
- Add cell lines and storage locations.
- Manage batches, log vial usage, and upload documents.
- Explore analytics and receive alerts.

## 🧩 Tech Stack
- **Backend:** Flask, SQLAlchemy, SQLite
- **Frontend:** HTML, CSS, Bootstrap 5, JavaScript
- **Visualization:** Anime.js, Chart.js
- **Auth:** Flask-Login

## 📄 License
MIT License. See `LICENSE` for details.

## 🙏 Acknowledgements
- Bootstrap, Font Awesome, Anime.js, Chart.js

---
For questions or support, open an issue or contact the maintainer.