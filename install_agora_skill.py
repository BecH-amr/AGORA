import os
import shutil
import sys

def main():
    # Detect local home directory
    home = os.path.expanduser("~")
    hermes_skills_dir = os.path.join(home, ".hermes", "skills", "agora")
    
    source_dir = os.path.join(os.path.dirname(__file__), "skills", "agora")
    
    if not os.path.exists(source_dir):
        print(f"Error: Source skill directory '{source_dir}' not found.", file=sys.stderr)
        sys.exit(1)
        
    print(f"Installing Agora skill to local Hermes skills directory: {hermes_skills_dir}")
    
    try:
        # Create destination directories if they don't exist
        os.makedirs(os.path.dirname(hermes_skills_dir), exist_ok=True)
        
        # Remove existing destination skill directory if it exists (for clean overwrite)
        if os.path.exists(hermes_skills_dir):
            shutil.rmtree(hermes_skills_dir)
            
        # Copy whole directory structure
        shutil.copytree(source_dir, hermes_skills_dir)
        print("Agora skill successfully installed!")
        sys.exit(0)
    except Exception as e:
        print(f"Error during installation: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main()
