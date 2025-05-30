# Cell Vault

A comprehensive web application for cell line handling and storage management, designed for laboratories and biotech companies.

## Features

### Core Features
- **Cell Line Registration**: Track detailed information about cell lines including name, source, species, cell type, passage number, genetic modifications, and contamination status.
- **Storage Location Tracking**: Manage freezer/fridge room numbers, freezer names, rack/shelf/box numbers, and vial positions.
- **Inventory Management**: Monitor vial counts, track current passage numbers, and log usage history.
- **Batch Information**: Record batch/lot numbers, thawing dates, expansion details, and cryopreservation dates.

### Operations & Workflow
- **Vial Check-in/Check-out System**: Track when vials are taken out or returned.
- **Freezer Map/Visualization**: Visual layout of freezers with clickable interface to see what is stored where.
- **Culture History Log**: Keep records of expansions, passage history, and any incidents.
- **Alerts and Reminders**: Get notified about low stock, old samples, and testing due dates.

### Documentation
- **Certificates Upload**: Upload STR authentication, mycoplasma test reports, etc.
- **Protocols**: Store internal SOPs for thawing, culturing, freezing, and testing.

### User & Access Management
- **User Roles**: Admin, Researcher, and Technician roles with appropriate permissions.
- **User Workspace Isolation**: Each user gets their own secure workspace with strict data isolation.
- **Audit Trail**: Track who modified what and when.

### Analytics
- **Usage Statistics**: Visualize cell line usage over time.
- **Vial Stock Trends**: Monitor inventory levels across cell lines.
- **Contamination Incident Rate**: Track contamination incidents over time.

## Installation

1. Clone the repository:
   ```
   git clone https://github.com/yourusername/cell_vault.git
   cd cell_vault
   ```

2. Create a virtual environment and activate it:
   ```
   python -m venv venv
   
   # On Windows
   venv\Scripts\activate
   
   # On macOS/Linux
   source venv/bin/activate
   ```

3. Install the required packages:
   ```
   pip install -r requirements.txt
   ```

4. Initialize the database:
   ```
   python app.py
   ```

5. Access the application:
   Open your web browser and navigate to `http://127.0.0.1:5000`

## Usage

1. **Register an Account**: Create a new account to get started.
2. **Add Cell Lines**: Register your cell lines with detailed information.
3. **Track Storage Locations**: Add storage locations for your cell lines.
4. **Manage Batches**: Record batch information and track vial counts.
5. **Log Usage**: Document when and why cell line vials are used.
6. **Upload Documents**: Store certificates and test reports.
7. **View Analytics**: Analyze usage patterns and inventory trends.

## Technologies Used

- **Backend**: Flask, SQLite, SQLAlchemy
- **Frontend**: HTML, CSS, JavaScript, Bootstrap 5
- **Animations**: Anime.js
- **Charts**: Chart.js
- **Authentication**: Flask-Login

## License

This project is licensed under the MIT License - see the LICENSE file for details.

## Acknowledgements

- Font Awesome for icons
- Bootstrap for UI components
- Anime.js for animations
- Chart.js for data visualization