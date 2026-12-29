# Made up. Nothing here is ever applied.
provider "aws" {
  region = "eu-west-1"
}

module "web" {
  source      = "../../modules/web"
  environment = "prod"
  servers     = 4
}
